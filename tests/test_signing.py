"""Feature: an Ed25519 signature on the archive manifest."""

import json
import os
import stat

from fastapi.testclient import TestClient

from app.main import create_app
from app.signing import ARCHIVE_PUB, SIG_NAME, ensure_key, main, sign_archive, verify_signature
from tests.conftest import AUTH, make_config


def _archive(tmp_path):
    base = tmp_path / "archive"
    base.mkdir()
    (base / "ARCHIVE-MANIFEST.json").write_text('{"items": []}', encoding="utf-8")
    (base / "SHA256SUMS").write_text("", encoding="utf-8")
    return base


def test_sign_and_verify_round_trip(tmp_path):
    base = _archive(tmp_path)
    data = tmp_path / "data"
    signed = sign_archive(str(base), data)
    assert signed["status"] == "signed" and (base / SIG_NAME).is_file() and (base / ARCHIVE_PUB).is_file()
    assert not (base / "manifest_ed25519.pem").exists()
    assert verify_signature(str(base), data)["status"] == "valid"
    assert verify_signature(str(base))["status"] == "valid_untrusted"
    if os.name != "nt":
        mode = stat.S_IMODE((data / "signing" / "manifest_ed25519.pem").stat().st_mode)
        assert mode == 0o600
    assert ensure_key(data)["key_id"] == signed["key_id"]


def test_any_change_breaks_the_signature(tmp_path):
    base = _archive(tmp_path)
    data = tmp_path / "data"
    sign_archive(str(base), data)
    (base / "SHA256SUMS").write_text("0" * 64 + "  evil.bin\n", encoding="utf-8")
    assert verify_signature(str(base), data)["status"] == "invalid"


def test_a_swapped_key_is_not_trusted(tmp_path):
    base = _archive(tmp_path)
    sign_archive(str(base), tmp_path / "attacker")
    result = verify_signature(str(base), tmp_path / "mine")
    assert result["status"] == "valid_untrusted"  # this computer has no key yet, so it cannot vouch
    ensure_key(tmp_path / "mine")
    body = json.loads((base / SIG_NAME).read_text())
    body["signature"] = body["signature"][:-4] + "AAA="
    (base / SIG_NAME).write_text(json.dumps(body))
    assert verify_signature(str(base), tmp_path / "mine")["status"] == "invalid"


def test_unsigned_and_cli(tmp_path, capsys):
    base = _archive(tmp_path)
    assert verify_signature(str(base))["status"] == "unsigned"
    assert main([str(base)]) == 1
    sign_archive(str(base), tmp_path / "data")
    assert main([str(base), str(tmp_path / "data")]) == 0
    assert '"valid"' in capsys.readouterr().out


def test_export_signs_and_verify_reports_it(tmp_path, clock, disk):
    client = TestClient(create_app(make_config(tmp_path, clock=clock, disk=disk)), headers=AUTH)
    assert client.get("/api/manifest/key").status_code == 404
    exported = client.post("/api/manifest/export").json()
    assert exported["signing"]["status"] == "signed"
    key = client.get("/api/manifest/key").json()
    assert key["key_id"] == exported["signing"]["key_id"] and "PUBLIC KEY" in key["public_key_pem"]
    verified = client.post("/api/manifest/verify").json()
    assert verified["signature"]["status"] == "valid" and verified["ok"]
    manifest = tmp_path / "nas" / "ARCHIVE-MANIFEST.json"
    manifest.write_text(manifest.read_text().replace('"offline": true', '"offline": false'))
    verified = client.post("/api/manifest/verify").json()
    assert verified["signature"]["status"] == "invalid" and not verified["ok"]
