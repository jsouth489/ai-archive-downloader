import json
import os
import stat
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from app import editions
from app.editions import Edition, LicenseError, check_license, load_plugins, sign_payload
from app.main import create_app
from app.routes import editions as edition_routes
from tests.conftest import AUTH, make_config


def _keys(folder):
    private = Ed25519PrivateKey.generate()
    pem = private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "vendor.pub").write_bytes(pem)
    return private


def _license(private, **overrides):
    payload = {
        "license_id": "L-1",
        "licensee": "Acme Labs",
        "edition": "pro",
        "seats": 5,
        "features": ["bom", "team_mode"],
        "issued": datetime.now(UTC).isoformat(),
        "expires": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
    }
    payload.update(overrides)
    return sign_payload(payload, private)


@pytest.fixture
def keyfolder(tmp_path, monkeypatch):
    folder = tmp_path / "vendor_keys"
    private = _keys(folder)
    monkeypatch.setenv("AI_ARCHIVE_VENDOR_KEYS_DIR", str(folder))
    return SimpleNamespace(folder=folder, private=private)


def test_community_by_default(tmp_path, keyfolder):
    edition = Edition.load(tmp_path / "data")
    status = edition.status()
    assert status["edition"] == "community"
    assert status["valid"] is False and status["installed"] is False
    assert edition.has("anything")
    assert edition.allows("compliance_export")
    assert "compliance_export" in status["gated_features"]
    assert status["policy_enforced"] is False


def test_round_trip_install_and_remove(tmp_path, keyfolder):
    data = tmp_path / "data"
    edition = Edition.load(data)
    status = edition.install(json.dumps(_license(keyfolder.private)))
    assert status["valid"] and status["edition"] == "pro" and status["seats"] == 5
    assert status["licensee"] == "Acme Labs" and status["features"] == ["bom", "team_mode"]
    path = data / "license.json"
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    again = Edition.load(data)
    assert again.valid and again.name() == "pro"
    assert again.remove()["edition"] == "community"
    assert not path.exists()


def test_rejects_tampered_expired_and_unknown_key(tmp_path, keyfolder):
    keys = editions.vendor_keys()
    body = _license(keyfolder.private)
    body["payload"]["seats"] = 500
    with pytest.raises(LicenseError, match="does not match"):
        check_license(body, keys)
    expired = _license(keyfolder.private, expires=(datetime.now(UTC) - timedelta(days=1)).isoformat())
    with pytest.raises(LicenseError, match="expired"):
        check_license(expired, keys)
    stranger = _license(Ed25519PrivateKey.generate())
    with pytest.raises(LicenseError, match="does not trust"):
        check_license(stranger, keys)
    with pytest.raises(LicenseError, match="edition"):
        check_license(_license(keyfolder.private, edition="enterprise"), keys)
    edition = Edition.load(tmp_path / "data")
    with pytest.raises(LicenseError):
        edition.install(json.dumps(stranger))
    with pytest.raises(LicenseError, match="JSON"):
        edition.install("not json")
    assert not (tmp_path / "data" / "license.json").exists()


def test_saved_license_that_expires_becomes_invalid(tmp_path, keyfolder):
    data = tmp_path / "data"
    Edition.load(data).install(json.dumps(_license(keyfolder.private)))
    later = Edition.load(data, clock=lambda: datetime.now(UTC) + timedelta(days=60))
    assert not later.valid and "expired" in later.status()["problem"]


def test_has_with_gated_features(tmp_path, keyfolder, monkeypatch):
    monkeypatch.setattr(editions, "GATED_FEATURES", frozenset({"bom", "transfer"}))
    edition = Edition.load(tmp_path / "data")
    assert not edition.has("bom") and edition.has("planner")
    edition.install(json.dumps(_license(keyfolder.private)))
    assert edition.has("bom") and not edition.has("transfer") and edition.has("planner")


def test_plugins_load_and_broken_ones_are_skipped(tmp_path, keyfolder):
    seen = []

    class Good:
        @staticmethod
        def register(app, edition):
            seen.append((app, edition))

    class Bad:
        @staticmethod
        def register(app, edition):
            raise RuntimeError("boom")

    entries = [SimpleNamespace(name="good", load=lambda: Good), SimpleNamespace(name="bad", load=lambda: Bad)]
    edition = Edition.load(tmp_path / "data")
    assert load_plugins("app", edition, entry_points=entries) == ["good"]
    assert seen == [("app", edition)]
    assert isinstance(load_plugins("app", edition), list)


def test_routes(tmp_path, keyfolder):
    app = create_app(make_config(tmp_path))
    edition_routes.register(app)
    with TestClient(app) as client:
        assert client.get("/api/edition", headers=AUTH).json()["edition"] == "community"
        bad = client.post("/api/edition/license", headers=AUTH, json={"text": "{}"})
        assert bad.status_code == 400
        good = client.post("/api/edition/license", headers=AUTH, json={"text": json.dumps(_license(keyfolder.private))})
        assert good.status_code == 200 and good.json()["edition"] == "pro"
        assert client.delete("/api/edition/license", headers=AUTH).json()["edition"] == "community"
        assert client.get("/api/edition").status_code in {401, 403}


def test_license_tool_round_trip(tmp_path, capsys):
    from tools import license_tool

    out = tmp_path / "keys"
    assert license_tool.main(["keygen", str(out)]) == 0
    assert license_tool.main(["keygen", str(out)]) == 1  # never replaces a key
    capsys.readouterr()
    assert license_tool.main(["issue", "--key", str(out / "vendor_ed25519.pem"), "--licensee", "Lab", "--seats", "2", "--features", "bom"]) == 0
    issued = capsys.readouterr().out
    lic = tmp_path / "lic.json"
    lic.write_text(issued)
    assert json.loads(issued)["payload"]["features"] == ["bom"]
    assert license_tool.main(["verify", str(lic), "--pub", str(out / "vendor_ed25519.pub")]) == 0


def test_vendor_key_folder_ships_no_key():
    assert list(editions.VENDOR_KEYS_DIR.glob("*.pub")) == []
    assert list(editions.VENDOR_KEYS_DIR.glob("*.pem")) == []
