"""Edition registry, feature gates, and the default-open local policy."""

import json
from datetime import UTC, datetime, timedelta

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from app import editions
from app.editions import Edition, feature_allowed, policy_enforced, sign_payload
from app.main import ROOT, create_app
from tests.conftest import AUTH, make_config


def _keys(folder):
    private = Ed25519PrivateKey.generate()
    pem = private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "vendor.pub").write_bytes(pem)
    return private


def _license(private, edition="pro", features=None):
    payload = {
        "license_id": "L-phase3",
        "licensee": "Lab",
        "edition": edition,
        "seats": 2,
        "features": features if features is not None else [],
        "issued": datetime.now(UTC).isoformat(),
        "expires": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
    }
    return sign_payload(payload, private)


def test_registry_lists_free_pro_and_team_features():
    assert editions.EDITIONS == ("free", "pro", "team") or "community" in editions.EDITIONS
    names = set(editions.GATED_FEATURES)
    assert "compliance_export" in names
    assert "airgap_drill_automation" in names
    assert "team_catalog_feeds" in names
    registry = editions.feature_registry()
    assert registry["compliance_export"]["edition"] == "pro"
    assert registry["airgap_drill_automation"]["edition"] == "pro"
    assert registry["team_catalog_feeds"]["edition"] == "team"
    assert registry["compliance_export"]["title"]
    for row in registry.values():
        assert "\u2014" not in row["title"] and "\u2013" not in row["title"]


def test_default_policy_is_open_so_local_work_is_never_blocked(tmp_path, monkeypatch):
    monkeypatch.delenv("AI_ARCHIVE_ENFORCE_LICENSE", raising=False)
    edition = Edition.load(tmp_path / "data")
    assert policy_enforced() is False
    assert policy_enforced(settings={"license_policy_enforced": False}) is False
    for name in editions.GATED_FEATURES:
        assert feature_allowed(edition, name, enforced=False) is True
        assert edition.allows(name, enforced=False) is True
    status = edition.status()
    assert status["policy_enforced"] is False
    assert set(status["gated_features"]) == set(editions.GATED_FEATURES)


def test_enforced_policy_blocks_gated_features_until_a_license_is_installed(tmp_path, monkeypatch):
    folder = tmp_path / "keys"
    private = _keys(folder)
    monkeypatch.setenv("AI_ARCHIVE_VENDOR_KEYS_DIR", str(folder))
    monkeypatch.setenv("AI_ARCHIVE_ENFORCE_LICENSE", "1")
    edition = Edition.load(tmp_path / "data")
    assert policy_enforced() is True
    assert edition.allows("compliance_export") is False
    assert edition.allows("planner") is True
    edition.install(json.dumps(_license(private, edition="pro")))
    assert edition.allows("compliance_export") is True
    assert edition.allows("airgap_drill_automation") is True
    assert edition.allows("team_catalog_feeds") is False
    edition.install(json.dumps(_license(private, edition="team")))
    assert edition.allows("team_catalog_feeds") is True


def test_settings_can_turn_the_policy_on(tmp_path, monkeypatch):
    monkeypatch.delenv("AI_ARCHIVE_ENFORCE_LICENSE", raising=False)
    assert policy_enforced(settings={"license_policy_enforced": True}) is True
    edition = Edition.load(tmp_path / "data")
    assert edition.allows("compliance_export", enforced=True) is False


def test_routes_stay_open_by_default_and_block_when_policy_is_on(tmp_path, monkeypatch):
    monkeypatch.delenv("AI_ARCHIVE_ENFORCE_LICENSE", raising=False)
    app = create_app(make_config(tmp_path))
    with TestClient(app, headers=AUTH) as client:
        status = client.get("/api/edition").json()
        assert status["policy_enforced"] is False
        assert "compliance_export" in status["gated_features"]
        # Default policy is open: the drill and compliance pack still run.
        assert client.post("/api/drill").status_code in {200, 400, 409}
        app.state.state.update_settings({"license_policy_enforced": True})
        blocked = client.post("/api/compliance/export")
        assert blocked.status_code == 403
        assert "license" in blocked.json()["detail"].lower() or "edition" in blocked.json()["detail"].lower()
        drill = client.post("/api/drill")
        assert drill.status_code == 403


def test_editions_doc_explains_keys_and_default_open_policy():
    text = (ROOT / "docs" / "EDITIONS.md").read_text(encoding="utf-8")
    assert "GATED_FEATURES" in text
    assert "license_policy_enforced" in text or "AI_ARCHIVE_ENFORCE_LICENSE" in text
    assert "compliance" in text.lower()
    assert "\u2014" not in text and "\u2013" not in text
