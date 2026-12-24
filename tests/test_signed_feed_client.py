"""Signed catalog feed client: verify, bearer token, and safe fallback."""

import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.catalog_feed import CatalogFeed, FeedError, effective_catalog_path, sign_catalog_bytes
from app.catalog_feed_client import fetch_signed_catalog, load_catalog_with_fallback
from app.main import ROOT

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


def _catalog(version="2026-12-20"):
    return {
        "version": version,
        "verified_on": version,
        "suites": [],
        "items": [{"id": "s01-001", "name": "Old", "relpath": "01-llms/old"}],
        "packs": [],
    }


class Server:
    def __init__(self, files):
        self.files = files
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append((url, dict(headers)))
        if url not in self.files:
            raise OSError("offline")
        return self.files[url]


def _serve(private, catalog, signer=None):
    data = json.dumps(catalog).encode()
    sig = json.dumps(sign_catalog_bytes(data, signer or private)).encode()
    return Server({URL: data, URL + ".sig": sig})


def test_client_fetches_and_verifies_a_signed_feed(key):
    server = _serve(key, _catalog())
    catalog = fetch_signed_catalog(URL, fetch=server, token="sub_abc")
    assert catalog["version"] == "2026-12-20"
    assert all(headers.get("Authorization") == "Bearer sub_abc" for _, headers in server.calls)


def test_client_rejects_tampered_and_unsigned_feeds(key):
    server = _serve(key, _catalog())
    server.files[URL] = json.dumps(_catalog("2099-01-01")).encode()
    with pytest.raises(FeedError, match="does not match its signature"):
        fetch_signed_catalog(URL, fetch=server)
    stranger = _serve(key, _catalog(), signer=Ed25519PrivateKey.generate())
    with pytest.raises(FeedError, match="does not trust"):
        fetch_signed_catalog(URL, fetch=stranger)


def test_fallback_uses_bundled_catalog_when_offline_or_unconfigured(tmp_path, key):
    shipped = ROOT / "data" / "catalog.json"
    bundled = json.loads(shipped.read_text(encoding="utf-8"))
    result = load_catalog_with_fallback(shipped, tmp_path / "data", feed_url="", fetch=None)
    assert result["source"] == "bundled"
    assert result["catalog"]["version"] == bundled["version"]
    assert result["ok"] is True

    def offline(url, headers):
        raise OSError("network down")

    fallen = load_catalog_with_fallback(shipped, tmp_path / "data", feed_url=URL, fetch=offline)
    assert fallen["source"] == "bundled"
    assert fallen["ok"] is True
    assert "could not" in fallen["message"].lower() or "offline" in fallen["message"].lower() or "download" in fallen["message"].lower()
    assert fallen["catalog"]["version"] == bundled["version"]


def test_fallback_rejects_a_bad_signature_and_keeps_the_local_catalog(tmp_path, key):
    shipped = ROOT / "data" / "catalog.json"
    bundled = json.loads(shipped.read_text(encoding="utf-8"))
    server = _serve(key, _catalog())
    server.files[URL] = b'{"version": "2099-01-01", "suites": [], "items": [], "packs": []}'
    result = load_catalog_with_fallback(shipped, tmp_path / "data", feed_url=URL, fetch=server)
    assert result["ok"] is False
    assert result["source"] == "bundled"
    assert result["catalog"]["version"] == bundled["version"]
    assert "signature" in result["message"].lower() or "match" in result["message"].lower()


def test_applied_override_is_used_only_while_the_signature_holds(tmp_path, key):
    shipped = tmp_path / "shipped.json"
    shipped.write_text(json.dumps({"version": "2026-12-12", "verified_on": "2026-12-12", "suites": [], "items": [], "packs": []}))
    server = _serve(key, _catalog("2026-12-20"))
    feed = CatalogFeed(tmp_path / "data", lambda: json.loads(shipped.read_text()), lambda: {"catalog_feed_url": URL}, fetch=server)
    feed.check()
    feed.apply()
    used = load_catalog_with_fallback(shipped, tmp_path / "data")
    assert used["source"] == "feed"
    assert used["catalog"]["version"] == "2026-12-20"
    (tmp_path / "data" / "catalog_override.json").write_text(json.dumps(_catalog("2099-01-01")))
    fallen = load_catalog_with_fallback(shipped, tmp_path / "data")
    assert fallen["source"] == "bundled"
    assert effective_catalog_path(shipped, tmp_path / "data") == shipped


def test_signed_feed_doc_covers_keygen_and_hosting():
    text = (ROOT / "docs" / "SIGNED-CATALOG-FEED.md").read_text(encoding="utf-8")
    assert "publish_catalog.py" in text
    assert "license_tool.py keygen" in text
    assert ".sig" in text
    assert "https" in text
    assert "\u2014" not in text and "\u2013" not in text
