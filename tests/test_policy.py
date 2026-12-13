"""Phase 4: policy rules checked before queueing."""

import pytest
from fastapi.testclient import TestClient

from app import config as app_config
from app.main import create_app
from app.policy import (
    DEFAULT_POLICY,
    check_queue,
    describe,
    evaluate,
    get_policy,
    is_active,
    policy_manifest_entry,
    validate_policy,
)
from app.routes import policy as policy_routes
from tests.conftest import AUTH, make_config

SAFE = {"local_formats": {"safetensors": 2}}
PICKLED = {"local_formats": {"pickle": 1}}


def _item(**extra):
    return {"id": "x1", "name": "Model X", "license": "Apache 2.0", "gb": 5.0, **extra}


def test_validate_normalizes_and_rejects():
    clean = validate_policy({"block_license_kinds": ["unknown", "restricted", "restricted"], "allow_ids": [" b ", "a", "b"], "max_item_gb": 50, "note": "  ok "})
    assert clean["block_license_kinds"] == ["restricted", "unknown"]
    assert clean["allow_ids"] == ["a", "b"] and clean["max_item_gb"] == 50.0 and clean["note"] == "ok"
    assert validate_policy(None) == DEFAULT_POLICY
    bad = [
        {"surprise": 1},
        {"block_license_kinds": ["mit"]},
        {"block_license_kinds": "open"},
        {"block_pickle": "yes"},
        {"max_item_gb": 0},
        {"max_item_gb": True},
        {"max_item_gb": 2_000_000},
        {"allow_ids": [""]},
        {"allow_ids": ["x"] * 1001},
        {"note": "n" * 2001},
    ]
    for payload in bad:
        with pytest.raises(ValueError):
            validate_policy(payload)
    with pytest.raises(ValueError):
        validate_policy(["not", "a", "dict"])


def test_get_policy_tolerates_missing_or_damaged_settings():
    assert get_policy({}) == DEFAULT_POLICY
    assert get_policy({"policy": "junk"}) == DEFAULT_POLICY
    assert get_policy({"policy": {"block_pickle": "maybe"}}) == DEFAULT_POLICY
    assert get_policy({"policy": {"block_gated": True}})["block_gated"] is True


def test_license_rules():
    policy = validate_policy({"block_license_kinds": ["restricted", "unknown"]})
    assert evaluate(_item(), SAFE, policy) == []
    assert "non-commercial" in evaluate(_item(license="CC-BY-NC-4.0"), SAFE, policy)[0]
    assert "unknown license" in evaluate(_item(license=""), SAFE, policy)[0]


def test_pickle_rule_and_scan_exemption():
    policy = validate_policy({"block_pickle": True})
    assert evaluate(_item(), SAFE, policy) == []
    assert "have not passed" in evaluate(_item(), PICKLED, policy)[0]
    assert evaluate(_item(), {**PICKLED, "pickle_scan": "clean"}, policy) == []
    assert "may hold" in evaluate(_item(method="hf_snapshot"), None, policy)[0]


def test_gated_size_and_allow_list():
    policy = validate_policy({"block_gated": True, "max_item_gb": 10})
    reasons = evaluate(_item(gated=True, gb=None, size_bytes_est=20_000_000_000), SAFE, policy)
    assert len(reasons) == 2 and "gated" in reasons[0] and "20.0 GB" in reasons[1]
    assert evaluate(_item(gb=9.9), SAFE, policy) == []
    allowed = validate_policy({"block_gated": True, "max_item_gb": 10, "allow_ids": ["x1"]})
    assert evaluate(_item(gated=True, gb=500), SAFE, allowed) == []


def test_check_queue_describe_and_manifest_entry():
    policy = validate_policy({"max_item_gb": 10, "block_gated": True, "allow_ids": ["ok"]})
    items = [_item(id="small", gb=1), _item(id="big", name="Big one", gb=99), _item(id="ok", gb=99)]
    result = check_queue(items, {"small": SAFE}, policy)
    assert result["allowed"] == ["small", "ok"] and result["policy_active"]
    assert result["blocked"][0]["id"] == "big" and result["blocked"][0]["name"] == "Big one"
    assert "gated repos" in result["summary"] and "1 item(s)" in result["summary"]
    assert not is_active(DEFAULT_POLICY) and "No policy rules" in describe(DEFAULT_POLICY)
    entry = policy_manifest_entry(policy)
    assert entry["format"] == "offline-ai-archive-policy-v1" and entry["active"] and entry["rules"]["max_item_gb"] == 10.0


def test_routes(tmp_path, monkeypatch):
    monkeypatch.setitem(app_config.DEFAULT_SETTINGS, "policy", dict(DEFAULT_POLICY))
    app = create_app(make_config(tmp_path))
    policy_routes.register(app)
    with TestClient(app) as client:
        first = client.get("/api/policy", headers=AUTH).json()
        assert first["active"] is False and first["policy"] == DEFAULT_POLICY
        saved = client.put("/api/policy", json={"policy": {"max_item_gb": 50}}, headers=AUTH)
        assert saved.status_code == 200 and saved.json()["policy"]["max_item_gb"] == 50.0
        assert client.get("/api/policy", headers=AUTH).json()["active"] is True
        raw = client.put("/api/policy", json={"block_gated": True}, headers=AUTH).json()
        assert raw["policy"]["block_gated"] is True and raw["policy"]["max_item_gb"] is None
        assert client.put("/api/policy", json={"max_item_gb": -1}, headers=AUTH).status_code == 400
        client.put("/api/policy", json={"max_item_gb": 50}, headers=AUTH)
        catalog = app.state.catalog
        big = next(item for item in catalog.items.values() if (item.get("gb") or 0) > 50)
        small = next(item for item in catalog.items.values() if 0 < (item.get("gb") or 0) < 50)
        check = client.post("/api/policy/check", json={"item_ids": [big["id"], small["id"]]}, headers=AUTH).json()
        assert check["allowed"] == [small["id"]] and check["blocked"][0]["id"] == big["id"]
        assert client.post("/api/policy/check", json={"item_ids": ["no-such-item"]}, headers=AUTH).status_code == 404
        assert client.get("/api/policy").status_code in (401, 403)


def test_a_client_that_omits_the_unsafe_pickle_rule_leaves_it_as_it_is(tmp_path):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.conftest import AUTH, make_config

    client = TestClient(create_app(make_config(tmp_path)))
    assert client.get("/api/policy", headers=AUTH).json()["policy"]["block_unsafe_pickle"] is True
    saved = client.put("/api/policy", json={"policy": {"block_gated": True}}, headers=AUTH).json()["policy"]
    assert saved["block_unsafe_pickle"] is True and saved["block_gated"] is True
    off = client.put("/api/policy", json={"policy": {"block_unsafe_pickle": False}}, headers=AUTH).json()["policy"]
    assert off["block_unsafe_pickle"] is False
