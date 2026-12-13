"""Find which item holds a file from its SHA256."""

import hashlib
import json

from fastapi.testclient import TestClient

from app.autosync import HASH_CACHE_NAME
from app.main import create_app
from tests.conftest import AUTH, make_config


def _client(tmp_path):
    app = create_app(make_config(tmp_path))
    return app, TestClient(app)


def test_a_bad_digest_is_refused(tmp_path):
    _app, client = _client(tmp_path)
    response = client.get("/api/lookup/sha256/not-a-digest", headers=AUTH)
    assert response.status_code == 400 and "64" in response.json()["detail"]


def test_found_in_the_hash_cache_the_manifest_and_upstream(tmp_path):
    app, client = _client(tmp_path)
    item = app.state.catalog.get("s01-001", [])
    base = tmp_path / "nas"
    folder = base / item["relpath"]
    folder.mkdir(parents=True)
    weights = folder / "model.safetensors"
    weights.write_bytes(b"weights")
    sha = hashlib.sha256(b"weights").hexdigest()
    info = weights.stat()
    cache = {"format": "offline-ai-archive-hash-cache-v1", "files": {str(weights): [info.st_size, info.st_mtime_ns, sha]}}
    (app.state.config.data_dir / HASH_CACHE_NAME).write_text(json.dumps(cache), encoding="utf-8")
    other = "b" * 64
    manifest = {"items": [{"id": "s01-001", "name": item["name"], "files": [{"path": item["relpath"] + "/extra.bin", "sha256": other, "size": 1}]}]}
    (base / "ARCHIVE-MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
    app.state.checksums.data = {"s01-003": {"files": [{"path": "tokenizer.json", "sha256": "c" * 64}]}}

    hit = client.get("/api/lookup/sha256/" + sha.upper(), headers=AUTH).json()
    assert hit["matches"][0]["item_id"] == "s01-001"
    assert hit["matches"][0]["path"] == item["relpath"] + "/model.safetensors"
    assert hit["matches"][0]["source"] == "hashed in this archive"
    from_manifest = client.get("/api/lookup/sha256/sha256:" + other, headers=AUTH).json()
    assert from_manifest["matches"][0]["source"] == "archive manifest"
    upstream = client.get("/api/lookup/sha256/" + "c" * 64, headers=AUTH).json()
    assert upstream["matches"][0]["item_id"] == "s01-003" and upstream["matches"][0]["source"] == "upstream checksum"
    miss = client.get("/api/lookup/sha256/" + "d" * 64, headers=AUTH).json()
    assert miss["matches"] == [] and "No file" in miss["message"]
