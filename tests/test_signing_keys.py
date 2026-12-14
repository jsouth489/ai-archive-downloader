"""The signing key can be backed up with a passphrase, restored on a new computer and rotated."""

from app.signing import (
    ARCHIVE_PUB,
    backup_key,
    ensure_key,
    restore_key,
    rotate_key,
    sign_archive,
    trust_key,
    trusted_keys,
    untrust_key,
    verify_signature,
)
from tests.conftest import AUTH, make_config

PASS = "correct horse battery staple"


def _archive(tmp_path, name="archive"):
    base = tmp_path / name
    base.mkdir()
    (base / "ARCHIVE-MANIFEST.json").write_text('{"items": []}', encoding="utf-8")
    (base / "SHA256SUMS").write_text("", encoding="utf-8")
    return base


def test_a_restored_key_on_a_new_computer_trusts_the_old_archive(tmp_path):
    base = _archive(tmp_path)
    old_computer = tmp_path / "old"
    sign_archive(str(base), old_computer)
    backup = backup_key(old_computer, PASS)
    assert "ENCRYPTED" in backup["private_key_pem"]
    new_computer = tmp_path / "new"
    assert verify_signature(str(base), new_computer)["status"] == "valid_untrusted"
    restored = restore_key(new_computer, backup, PASS)
    assert restored["key_id"] == ensure_key(old_computer)["key_id"]
    assert verify_signature(str(base), new_computer)["status"] == "valid"


def test_a_wrong_passphrase_or_a_short_one_is_refused(tmp_path):
    data = tmp_path / "data"
    backup = backup_key(data, PASS)
    for bad in ("wrong passphrase!!", ""):
        try:
            restore_key(tmp_path / "other", backup, bad)
        except ValueError as exc:
            assert "passphrase" in str(exc)
        else:
            raise AssertionError("expected a refusal")
    try:
        backup_key(data, "short")
    except ValueError as exc:
        assert "12" in str(exc)
    else:
        raise AssertionError("expected a refusal")


def test_rotation_keeps_old_archives_valid(tmp_path):
    base = _archive(tmp_path)
    data = tmp_path / "data"
    first = sign_archive(str(base), data)["key_id"]
    rotated = rotate_key(data)
    assert rotated["retired"] == first and rotated["key_id"] != first
    assert verify_signature(str(base), data)["status"] == "valid"
    assert first in {row["key_id"] for row in trusted_keys(data)}
    again = _archive(tmp_path, "second")
    assert sign_archive(str(again), data)["key_id"] == rotated["key_id"]


def test_a_trusted_key_from_another_computer_counts_as_valid(tmp_path):
    base = _archive(tmp_path)
    other = tmp_path / "other"
    sign_archive(str(base), other)
    mine = tmp_path / "mine"
    pem = (base / ARCHIVE_PUB).read_text(encoding="ascii")
    added = trust_key(mine, pem, "Lab NAS")
    result = verify_signature(str(base), mine)
    assert result["status"] == "valid" and "trust" in result["message"]
    assert untrust_key(mine, added["key_id"])
    assert verify_signature(str(base), mine)["status"] == "valid_untrusted"
    assert not untrust_key(mine, "../../etc")


def test_a_non_key_is_refused(tmp_path):
    try:
        trust_key(tmp_path, "-----BEGIN PUBLIC KEY-----\nnope\n-----END PUBLIC KEY-----\n")
    except ValueError:
        pass
    else:
        raise AssertionError("expected a refusal")


def test_signing_routes(tmp_path):
    from fastapi.testclient import TestClient

    from app.main import create_app

    app = create_app(make_config(tmp_path))
    with TestClient(app, headers=AUTH) as client:
        backup = client.post("/api/signing/backup", json={"passphrase": PASS}).json()
        first = backup["key_id"]
        assert client.get("/api/signing").json()["key_id"] == first
        assert client.post("/api/signing/backup", json={"passphrase": "short"}).status_code == 400
        rotated = client.post("/api/signing/rotate").json()
        status = client.get("/api/signing").json()
        assert status["key_id"] == rotated["key_id"] and first in [row["key_id"] for row in status["trusted"]]
        back = client.post("/api/signing/restore", json={"backup": backup, "passphrase": PASS}).json()
        assert back["key_id"] == first and back["replaced"] == rotated["key_id"]
        assert client.post("/api/signing/restore", json={"backup": backup, "passphrase": "nope nope nope"}).status_code == 400
        assert client.delete("/api/signing/trusted/" + rotated["key_id"]).json() == {"removed": rotated["key_id"]}
        assert client.delete("/api/signing/trusted/" + rotated["key_id"]).status_code == 404
