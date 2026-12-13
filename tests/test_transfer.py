"""Phase 5: signed transfer packs for one-way moves."""

import base64
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import transfer
from app.main import ROOT, create_app
from app.routes import storage
from app.transfer import TransferError, TransferJob, pack, unpack, verify
from tests.conftest import AUTH, make_config

MB = 1024 * 1024


def _archive(base, files):
    rows = {}
    for rel, data in files.items():
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        item = rel.split("/")[0]
        rows.setdefault(item, []).append({"path": rel, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    (base / "ARCHIVE-MANIFEST.json").write_text(json.dumps({"items": [{"id": key, "files": value} for key, value in rows.items()]}))


FILES = {
    "big/model.bin": os.urandom(int(2.5 * MB)),
    "big/config.json": b"{}",
    "small/readme.md": b"hello",
    "small/empty.txt": b"",
}


def _packed(tmp_path, item_ids=None):
    base = tmp_path / "archive"
    _archive(base, FILES)
    out = tmp_path / "pack"
    result = pack(str(base), str(out), tmp_path / "data", chunk_bytes=MB, item_ids=item_ids)
    return base, out, result


def test_pack_splits_into_chunks_and_signs_the_index(tmp_path):
    base, out, result = _packed(tmp_path)
    index = json.loads((out / "INDEX.json").read_text())
    assert result["chunk_count"] == 3 and index["chunk_count"] == 3
    assert all((out / chunk["name"]).stat().st_size <= MB for chunk in index["chunks"])
    model = next(row for row in index["files"] if row["path"] == "big/model.bin")
    assert len(model["segments"]) == 3 and sum(seg["length"] for seg in model["segments"]) == model["size"]
    assert (out / "INDEX.json.sig").is_file() and (out / "TRANSFER.pub").is_file()
    assert not list(out.glob("*.partial"))
    report = verify(out)
    assert report["ok"] and report["signature"]["status"] == "valid_untrusted" and report["chunks_checked"] == 3


def test_unpack_rebuilds_every_file(tmp_path):
    base, out, _ = _packed(tmp_path)
    dest = tmp_path / "far-side"
    result = unpack(out, dest)
    assert result["ok"] and result["written"] == len(FILES)
    for rel, data in FILES.items():
        assert (dest / rel).read_bytes() == data
    again = unpack(out, dest)
    assert again["written"] == 0 and again["skipped"] == len(FILES)


def test_trusted_key_check(tmp_path):
    base, out, _ = _packed(tmp_path)
    trusted = (tmp_path / "data" / "signing" / "manifest_ed25519.pub").read_bytes()
    assert verify(out, trusted)["signature"]["status"] == "valid"
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    other = Ed25519PrivateKey.generate().public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    assert verify(out, other)["signature"]["status"] == "invalid"


def test_tampered_chunk_or_index_is_caught_and_nothing_unpacks(tmp_path):
    base, out, _ = _packed(tmp_path)
    chunk = out / "chunk-00002.bin"
    data = bytearray(chunk.read_bytes())
    data[10] ^= 0xFF
    chunk.write_bytes(bytes(data))
    report = verify(out)
    assert not report["ok"] and report["bad_chunks"] == ["chunk-00002.bin"]
    dest = tmp_path / "dest"
    with pytest.raises(TransferError):
        unpack(out, dest)
    assert not dest.exists() or not any(dest.rglob("*"))
    base, out, _ = _packed(tmp_path / "two")
    index = json.loads((out / "INDEX.json").read_text())
    index["files"][0]["sha256"] = "0" * 64
    (out / "INDEX.json").write_text(json.dumps(index))
    assert verify(out)["signature"]["status"] == "invalid"


def test_unpack_refuses_paths_that_escape_dest(tmp_path):
    base, out, _ = _packed(tmp_path)
    index = json.loads((out / "INDEX.json").read_text())
    index["files"][0]["path"] = "../../escape.bin"
    body = (json.dumps(index, indent=2) + "\n").encode()
    (out / "INDEX.json").write_bytes(body)
    from app.signing import ensure_key

    key = ensure_key(tmp_path / "data")
    signed = {"format": transfer.SIG_FORMAT, "key_id": key["key_id"], "index_sha256": hashlib.sha256(body).hexdigest()}
    signature = key["private"].sign(json.dumps(signed, sort_keys=True, separators=(",", ":")).encode())
    (out / "INDEX.json.sig").write_text(json.dumps({**signed, "algorithm": "ed25519", "signature": base64.b64encode(signature).decode()}))
    report = verify(out)
    assert not report["ok"] and any("leave" in problem for problem in report["problems"])
    with pytest.raises(TransferError):
        unpack(out, tmp_path / "dest")
    assert not (tmp_path / "escape.bin").exists()


def test_pack_for_chosen_items_and_folder_checks(tmp_path):
    base, out, result = _packed(tmp_path, ["small"])
    index = json.loads((out / "INDEX.json").read_text())
    assert {row["path"] for row in index["files"]} == {"small/readme.md", "small/empty.txt"} and index["item_ids"] == ["small"]
    with pytest.raises(TransferError):
        pack(str(base), str(out), tmp_path / "data", chunk_bytes=MB)
    with pytest.raises(TransferError):
        pack(str(base), str(base / "inside"), tmp_path / "data", chunk_bytes=MB)
    with pytest.raises(TransferError):
        pack(str(base), str(tmp_path / "x"), tmp_path / "data", chunk_bytes=MB, item_ids=["nope"])


def test_changed_file_aborts_and_leaves_no_chunks(tmp_path):
    base = tmp_path / "archive"
    _archive(base, FILES)
    (base / "small/readme.md").write_bytes(b"changed")
    out = tmp_path / "pack"
    with pytest.raises(TransferError):
        pack(str(base), str(out), tmp_path / "data", chunk_bytes=MB)
    assert not list(out.glob("chunk-*")) and not (out / "INDEX.json").exists()


def test_cli_runs_standalone(tmp_path):
    base, out, _ = _packed(tmp_path)
    dest = tmp_path / "cli-dest"
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    check = subprocess.run([sys.executable, "-m", "app.transfer", "verify", str(out)], capture_output=True, text=True, env=env, cwd=tmp_path)
    assert check.returncode == 0, check.stdout + check.stderr
    run = subprocess.run([sys.executable, "-m", "app.transfer", "unpack", str(out), str(dest)], capture_output=True, text=True, env=env, cwd=tmp_path)
    assert run.returncode == 0 and json.loads(run.stdout)["written"] == len(FILES)
    bad = subprocess.run([sys.executable, "-m", "app.transfer"], capture_output=True, text=True, env=env, cwd=tmp_path)
    assert bad.returncode == 2


def test_job_and_routes(tmp_path):
    config = make_config(tmp_path)
    app = create_app(config)
    storage.register(app)
    base = tmp_path / "nas"
    _archive(base, {"a/one.bin": b"1" * 100, "b/two.bin": b"2" * 100})
    out = tmp_path / "usb"
    with TestClient(app) as client:
        response = client.post("/api/transfer/pack", json={"out_dir": str(out), "chunk_gb": 0.002}, headers=AUTH)
        assert response.status_code == 200, response.text
        status = _wait(client)
        assert status["status"] == "done" and status["result"]["file_count"] == 2, status
        assert client.post("/api/transfer/verify", json={"in_dir": str(out)}, headers=AUTH).status_code == 200
        status = _wait(client)
        assert status["mode"] == "verify" and status["report"]["ok"]
        assert client.post("/api/transfer/pack", json={"out_dir": str(base / "x"), "chunk_gb": 1}, headers=AUTH).status_code == 400
        assert client.post("/api/transfer/verify", json={"in_dir": str(tmp_path / "nothing")}, headers=AUTH).status_code == 400
    job = TransferJob(tmp_path / "data")
    with pytest.raises(TransferError):
        job.start_pack(str(base), str(tmp_path / "y"), 0.0001)


def _wait(client):
    for _ in range(300):
        status = client.get("/api/transfer", headers=AUTH).json()
        if status["status"] != "running":
            return status
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_module_has_no_web_imports():
    source = Path(transfer.__file__).read_text()
    assert "fastapi" not in source and "from app.catalog" not in source
