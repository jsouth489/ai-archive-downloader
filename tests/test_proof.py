"""Feature: a signed AI bill of materials and signed in-toto attestations of each archived item."""

import base64
import json

import pytest
from fastapi.testclient import TestClient

from app.aibom import BOM_NAME, build_bom, export_bom, licenses, purl, verify_bom
from app.attest import (
    ATTEST_DIR,
    PAYLOAD_TYPE,
    export_attestations,
    open_envelope,
    pae,
    sign_envelope,
    statement,
    verify_attestations,
)
from app.main import create_app
from app.manifest import MANIFEST_NAME, export_manifest
from app.routes import proof
from app.signing import ensure_key
from tests.conftest import AUTH, make_config

pytest.importorskip("cryptography")


def _archive(tmp_path):
    base = tmp_path / "nas"
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    folder = base / "02-models" / "tiny"
    folder.mkdir(parents=True)
    (folder / "model.safetensors").write_bytes(b"weights-v1")
    (folder / "config.json").write_text('{"a": 1}', encoding="utf-8")
    items = [
        {"id": "tiny", "name": "Tiny model", "method": "hf_snapshot", "src": "org/tiny", "license": "Apache-2.0",
         "category": "models", "suite": 2, "tier": "core", "relpath": "02-models/tiny", "maker": "Org"},
        {"id": "untouched", "name": "Not downloaded", "method": "http", "src": "https://example.com/x.zip",
         "download_url": "https://example.com/x.zip", "license": "MIT", "relpath": "09-x/x.zip"},
    ]
    records = {"tiny": {"status": "completed", "resolved_revision": "abc123", "checksum_status": "verified", "pickle_scan": "clean"}}
    return str(base), data, items, records


def test_purl_and_license_mapping():
    assert purl({"method": "hf_snapshot", "src": "org/tiny"}, "abc") == "pkg:huggingface/org/tiny@abc"
    assert purl({"method": "git", "src": "https://github.com/owner/repo.git"}, "v1") == "pkg:github/owner/repo@v1"
    assert purl({"method": "docker", "docker_image": "ollama/ollama:0.5"}, "") == "pkg:docker/ollama/ollama@0.5"
    assert purl({"id": "x", "method": "http", "download_url": "https://e.com/x.zip"}, "").startswith("pkg:generic/x?download_url=")
    assert licenses("Apache-2.0") == [{"license": {"id": "Apache-2.0"}}]
    assert licenses("Llama 3 Community License")[0]["license"].get("name")


def test_bom_shape_lists_only_archived_items_with_hashes(tmp_path):
    base, _, items, records = _archive(tmp_path)
    bom = build_bom(base, items, records)
    assert bom["bomFormat"] == "CycloneDX" and bom["specVersion"] == "1.6"
    assert bom["serialNumber"].startswith("urn:uuid:")
    assert [component["bom-ref"] for component in bom["components"]] == ["item:tiny"]
    component = bom["components"][0]
    assert component["type"] == "machine-learning-model" and component["version"] == "abc123"
    assert component["purl"] == "pkg:huggingface/org/tiny@abc123"
    files = {row["name"]: row for row in component["components"]}
    assert set(files) == {"02-models/tiny/config.json", "02-models/tiny/model.safetensors"}
    assert files["02-models/tiny/model.safetensors"]["hashes"][0]["alg"] == "SHA-256"
    props = {row["name"]: row["value"] for row in component["properties"]}
    assert props["offline-ai-archive:pickle-scan"] == "clean"
    assert bom["dependencies"] == [{"ref": "archive", "dependsOn": ["item:tiny"]}]


def test_bom_signature_round_trip_and_tamper(tmp_path):
    base, data, items, records = _archive(tmp_path)
    result = export_bom(base, items, records, data)
    assert result["component_count"] == 1 and result["file_count"] == 2
    assert result["signature"]["status"] == "signed"
    assert verify_bom(base, data)["status"] == "valid"
    assert verify_bom(base, None)["status"] == "valid_untrusted"
    assert verify_bom(base, None, ensure_key(data)["public_pem"])["status"] == "valid"
    path = tmp_path / "nas" / BOM_NAME
    path.write_text(path.read_text(encoding="utf-8").replace("Tiny model", "Evil model"), encoding="utf-8")
    assert verify_bom(base, data)["status"] == "invalid"
    path.unlink()
    assert verify_bom(base, data)["status"] == "missing"


def test_bom_signed_with_another_key_is_invalid(tmp_path):
    base, data, items, records = _archive(tmp_path)
    export_bom(base, items, records, data)
    other = tmp_path / "other"
    other.mkdir()
    (tmp_path / "nas" / "ARCHIVE-MANIFEST.pub").write_bytes(ensure_key(other)["public_pem"])
    assert verify_bom(base, None)["status"] == "invalid"


def test_bom_reuses_manifest_digests_and_skips_its_own_files(tmp_path):
    base, data, items, records = _archive(tmp_path)
    export_manifest(base, items, records)
    manifest = json.loads((tmp_path / "nas" / MANIFEST_NAME).read_text(encoding="utf-8"))
    manifest["items"][0]["files"][0]["sha256"] = "f" * 64
    (tmp_path / "nas" / MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")
    bom = build_bom(base, items, records)
    assert "f" * 64 in json.dumps(bom)
    export_bom(base, items, records, data)
    export_manifest(base, items, records)
    rows = json.loads((tmp_path / "nas" / MANIFEST_NAME).read_text(encoding="utf-8"))["items"][0]["files"]
    assert all("AI-BOM" not in row["path"] for row in rows)


def test_dsse_pae_and_envelope_round_trip(tmp_path):
    assert pae("t", b"ab") == b"DSSEv1 1 t 2 ab"
    key = ensure_key(tmp_path)
    body = statement({"id": "tiny", "name": "Tiny"}, {"status": "completed"}, [{"path": "a.bin", "sha256": "0" * 64}])
    assert body["_type"] == "https://in-toto.io/Statement/v1" and body["subject"][0]["digest"]["sha256"] == "0" * 64
    envelope = sign_envelope(body, key["private"], key["key_id"])
    assert envelope["payloadType"] == PAYLOAD_TYPE
    status, opened, found = open_envelope(envelope, [("valid", key["public_pem"])])
    assert status == "valid" and opened == body and found == key["key_id"]
    changed = dict(body, subject=[{"name": "a.bin", "digest": {"sha256": "1" * 64}}])
    forged = dict(envelope, payload=base64.b64encode(json.dumps(changed).encode()).decode())
    assert open_envelope(forged, [("valid", key["public_pem"])])[0] == "invalid"
    other = ensure_key(tmp_path / "other")
    assert open_envelope(envelope, [("valid", other["public_pem"])])[0] == "invalid"
    assert open_envelope({"payloadType": "x"}, [("valid", key["public_pem"])])[0] == "invalid"


def test_attestations_export_verify_mismatch_and_changed_files(tmp_path):
    base, data, items, records = _archive(tmp_path)
    result = export_attestations(base, items, records, data)
    assert result["written"] == 1 and result["items"][0]["file"] == f"{ATTEST_DIR}/tiny.intoto.jsonl"
    assert (tmp_path / "nas" / ATTEST_DIR / "INDEX.json").is_file()
    assert verify_attestations(base, data)["status"] == "valid"
    assert verify_attestations(base, None)["status"] == "valid_untrusted"
    assert verify_attestations(base, data, check_files=True)["status"] == "valid"
    (tmp_path / "nas" / "02-models" / "tiny" / "model.safetensors").write_bytes(b"weights-v2")
    assert verify_attestations(base, data)["status"] == "valid"
    checked = verify_attestations(base, data, check_files=True)
    assert checked["status"] == "mismatch" and "changed" in checked["items"][0]["problems"][0]
    export_manifest(base, items, records)
    assert verify_attestations(base, data)["status"] == "mismatch"
    envelope_path = tmp_path / "nas" / ATTEST_DIR / "tiny.intoto.jsonl"
    envelope = json.loads(envelope_path.read_text(encoding="utf-8"))
    envelope["signatures"][0]["sig"] = base64.b64encode(b"\x00" * 64).decode()
    envelope_path.write_text(json.dumps(envelope) + "\n", encoding="utf-8")
    assert verify_attestations(base, data)["status"] == "invalid"


def test_attestations_missing_and_skip_items_without_files(tmp_path):
    base, data, items, records = _archive(tmp_path)
    assert verify_attestations(base, data)["status"] == "missing"
    records["untouched"] = {"status": "completed"}
    result = export_attestations(base, items, records, data)
    assert result["skipped"] == ["untouched"] and result["written"] == 1


def test_proof_routes(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk))
    proof.register(app)
    item = {
        "id": "custom-file", "name": "Custom file", "suite": 10, "tier": "opt", "kind": "web", "method": "http",
        "src": "https://example.com/a.bin", "download_url": "https://example.com/a.bin", "license": "MIT",
        "gb": 1, "size_bytes_est": 1, "note": "", "include": [], "exclude": [], "relpath": "10-glue/custom/a.bin",
    }
    app.state.custom.add_item(item)
    target = tmp_path / "nas" / "10-glue" / "custom" / "a.bin"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"payload")
    app.state.state.update_record(item["id"], status="completed")
    client = TestClient(app, headers=AUTH)
    assert client.get("/api/bom").json().get("exists") is False
    exported = client.post("/api/bom/export", json={}).json()
    assert exported["path"] == BOM_NAME and exported["component_count"] >= 1 and exported["signature"]["status"] == "signed"
    assert client.get("/api/bom").json()["exists"] is True
    assert client.post("/api/bom/verify").json()["status"] == "valid"
    assert client.post("/api/attestations/verify").json()["status"] == "missing"
    written = client.post("/api/attestations/export").json()
    assert any(row["id"] == item["id"] for row in written["items"])
    assert client.get("/api/attestations").json()["count"] == written["written"]
    assert client.post("/api/attestations/verify", json={"check_files": True}).json()["status"] == "valid"
    target.write_bytes(b"changed")
    assert client.post("/api/attestations/verify", json={"check_files": True}).json()["status"] == "mismatch"
    assert client.post("/api/bom/export").status_code == 200
    app.state.state.chosen = False
    assert client.post("/api/bom/export").status_code == 409
    assert client.post("/api/attestations/export").status_code == 409
    assert TestClient(app).get("/api/bom").status_code in {401, 403}
