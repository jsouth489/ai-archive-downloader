import json
import os
import stat

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from app.catalog_feed import CatalogFeed, FeedError, effective_catalog_path, sign_catalog_bytes, version_key
from app.main import ROOT, create_app
from app.routes import editions as edition_routes
from tests.conftest import AUTH, make_config

URL = "https://feed.example.com/catalog.json"


@pytest.fixture
def key(tmp_path, monkeypatch):
    private = Ed25519PrivateKey.generate()
    folder = tmp_path / "keys"
    folder.mkdir()
    pem = private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    (folder / "pub.pub").write_bytes(pem)
    monkeypatch.setenv("AI_ARCHIVE_VENDOR_KEYS_DIR", str(folder))
    monkeypatch.delenv("AI_ARCHIVE_FEED_TOKEN", raising=False)
    monkeypatch.delenv("AI_ARCHIVE_FEED_URL", raising=False)
    return private


def _catalog(version="2026-12-20", extra=1):
    items = [{"id": "s01-001", "name": "Old", "relpath": "01-llms/old"}]
    items += [{"id": f"n-{i}", "name": f"New {i}", "relpath": f"01-llms/new{i}"} for i in range(extra)]
    return {"version": version, "verified_on": version, "suites": [], "items": items, "packs": []}


class Server:
    def __init__(self, files):
        self.files = files
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append((url, dict(headers)))
        return self.files[url]


def _serve(private, catalog, signer=None):
    data = json.dumps(catalog).encode()
    sig = json.dumps(sign_catalog_bytes(data, signer or private)).encode()
    return Server({URL: data, URL + ".sig": sig})


def _feed(tmp_path, server, current=None, url=URL):
    current = current or {"version": "2026-12-12", "verified_on": "2026-12-12", "items": [{"id": "s01-001"}]}
    return CatalogFeed(tmp_path / "data", lambda: current, lambda: {"catalog_feed_url": url}, fetch=server)


def test_version_key_orders_dates_and_suffixes():
    assert version_key({"version": "2026-12-12"}) < version_key({"version": "2026-12-12.2"}) < version_key({"version": "2027-01-03"})


def test_check_and_apply_good_feed(tmp_path, key):
    server = _serve(key, _catalog(extra=2))
    feed = _feed(tmp_path, server)
    result = feed.check()
    assert result["ok"] and result["newer"] and result["pending_version"] == "2026-12-20"
    assert [row["id"] for row in result["new_items"]] == ["n-0", "n-1"]
    applied = feed.apply()
    assert applied["restart_needed"] and applied["applied_feed"]
    data = tmp_path / "data"
    assert (data / "catalog_override.json").is_file() and (data / "catalog_override.json.sig").is_file()
    shipped = tmp_path / "shipped.json"
    shipped.write_text(json.dumps({"version": "2026-12-12", "verified_on": "2026-12-12"}))
    assert effective_catalog_path(shipped, data) == data / "catalog_override.json"
    # A changed override is ignored at start-up.
    (data / "catalog_override.json").write_text(json.dumps(_catalog("2099-01-01")))
    assert effective_catalog_path(shipped, data) == shipped


def test_effective_path_falls_back_without_override_or_when_not_newer(tmp_path, key):
    shipped = ROOT / "data" / "catalog.json"
    assert effective_catalog_path(shipped, tmp_path) == shipped
    server = _serve(key, _catalog("2026-12-20"))
    feed = _feed(tmp_path, server)
    feed.check()
    feed.apply()
    newer_shipped = tmp_path / "shipped.json"
    newer_shipped.write_text(json.dumps({"version": "2027-02-01"}))
    assert effective_catalog_path(newer_shipped, tmp_path / "data") == newer_shipped
    assert feed.revert()["applied_feed"] is False


def test_bad_signature_unknown_key_and_tampered_file(tmp_path, key):
    stranger = _serve(key, _catalog(), signer=Ed25519PrivateKey.generate())
    result = _feed(tmp_path, stranger).check()
    assert not result["ok"] and "does not trust" in result["message"]
    server = _serve(key, _catalog())
    server.files[URL] = json.dumps(_catalog(extra=5)).encode()
    result = _feed(tmp_path, server).check()
    assert not result["ok"] and "does not match its signature" in result["message"]
    with pytest.raises(FeedError, match="Check the feed first"):
        _feed(tmp_path, server).apply()


def test_rollback_is_refused(tmp_path, key):
    server = _serve(key, _catalog("2026-11-01"))
    result = _feed(tmp_path, server).check()
    assert not result["ok"] and "older" in result["message"]
    same = _serve(key, {**_catalog("2026-12-12"), "verified_on": "2026-12-12"})
    result = _feed(tmp_path, same).check()
    assert result["ok"] and result["newer"] is False


def test_bad_catalog_contents_are_refused(tmp_path, key):
    escape = _catalog()
    escape["items"][0]["relpath"] = "../outside"
    assert "leaves the archive" in _feed(tmp_path, _serve(key, escape)).check()["message"]
    dup = _catalog()
    dup["items"].append(dict(dup["items"][0]))
    assert "twice" in _feed(tmp_path, _serve(key, dup)).check()["message"]


def test_https_only_and_unset(tmp_path, key):
    server = _serve(key, _catalog())
    assert "https" in _feed(tmp_path, server, url="http://feed.example.com/c.json").check()["message"]
    assert "No catalog feed" in _feed(tmp_path, server, url="").check()["message"]
    assert server.calls == []


def test_no_keys_installed(tmp_path, key, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("AI_ARCHIVE_VENDOR_KEYS_DIR", str(empty))
    assert "No publisher key" in _feed(tmp_path, _serve(key, _catalog())).check()["message"]


def test_subscription_token_sent_but_never_shown(tmp_path, key):
    server = _serve(key, _catalog())
    feed = _feed(tmp_path, server)
    status = feed.set_token("sub_secret123")
    assert status["token_set"] is True and "sub_secret123" not in json.dumps(status)
    token_file = tmp_path / "data" / "feed_token"
    if os.name != "nt":
        assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    feed.check()
    assert all(headers.get("Authorization") == "Bearer sub_secret123" for _, headers in server.calls)
    assert "sub_secret123" not in (tmp_path / "data" / "catalog_feed.json").read_text()
    with pytest.raises(FeedError):
        feed.set_token("has space")
    assert feed.set_token("")["token_set"] is False


def test_feed_routes(tmp_path, key):
    app = create_app(make_config(tmp_path))
    server = _serve(key, {**_catalog("2027-01-01"), "items": [{"id": "z-1", "name": "Z", "relpath": "01-llms/z"}]})
    app.state.catalog_feed = CatalogFeed(app.state.config.data_dir, lambda: app.state.catalog.data, lambda: {"catalog_feed_url": URL}, fetch=server)
    edition_routes.register(app)
    with TestClient(app) as client:
        assert client.get("/api/catalog-feed", headers=AUTH).json()["configured"] is True
        assert client.post("/api/catalog-feed/apply", headers=AUTH).status_code == 400
        checked = client.post("/api/catalog-feed/check", headers=AUTH).json()
        assert checked["ok"] and checked["newer"]
        applied = client.post("/api/catalog-feed/apply", headers=AUTH)
        assert applied.status_code == 200 and applied.json()["restart_needed"]
        assert client.post("/api/catalog-feed/token", headers=AUTH, json={"token": "abc"}).json()["token_set"]


def test_publish_tool_signs_without_changing(tmp_path, key):
    from tools import license_tool, publish_catalog

    keys = tmp_path / "vk"
    license_tool.main(["keygen", str(keys)])
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps(_catalog()))
    before = catalog.read_bytes()
    assert publish_catalog.main([str(catalog), "--key", str(keys / "vendor_ed25519.pem")]) == 0
    assert catalog.read_bytes() == before
    sig = json.loads((tmp_path / "catalog.json.sig").read_text())
    assert sig["format"] == "offline-ai-archive-catalog-signature-v1"
