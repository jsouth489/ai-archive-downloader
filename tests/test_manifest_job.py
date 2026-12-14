"""Manifest export runs in the background with progress, and reuses digests that cannot have changed."""

import json
import os
import threading

from fastapi.testclient import TestClient

from app.main import create_app
from app.manifest import HashCache, _hash_file
from tests.conftest import AUTH, make_config

ITEM = "s02-012"


def _app_with_files(tmp_path):
    app = create_app(make_config(tmp_path))
    item = app.state.catalog.get(ITEM)
    folder = tmp_path / "nas" / item["relpath"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "a.bin").write_bytes(b"a" * 1000)
    (folder / "b.bin").write_bytes(b"b" * 2000)
    app.state.state.update_record(ITEM, status="completed")
    return app, folder


def _wait(client):
    for _ in range(400):
        status = client.get("/api/manifest/export/status").json()
        if status["status"] != "running":
            return status
        threading.Event().wait(0.02)
    raise AssertionError("the export did not finish")


def test_background_export_reports_progress_and_signs(tmp_path):
    app, _folder = _app_with_files(tmp_path)
    with TestClient(app, headers=AUTH) as client:
        started = client.post("/api/manifest/export/start").json()
        assert started["files_total"] == 2 and started["bytes_total"] == 3000
        done = _wait(client)
        assert done["status"] == "done", done
        assert done["files_done"] == 2 and done["bytes_done"] == 3000 and done["signing"]["status"] == "signed"
        manifest = client.get("/api/manifest/file")
        assert manifest.status_code == 200 and json.loads(manifest.content)["file_count"] == 2


def test_a_second_export_reuses_unchanged_digests_and_rereads_changed_files(tmp_path):
    app, folder = _app_with_files(tmp_path)
    with TestClient(app, headers=AUTH) as client:
        client.post("/api/manifest/export/start")
        assert _wait(client)["hash_cache"] == {"reused": 0, "read": 2}
        client.post("/api/manifest/export/start")
        assert _wait(client)["hash_cache"] == {"reused": 2, "read": 0}
        (folder / "a.bin").write_bytes(b"c" * 1001)
        client.post("/api/manifest/export/start")
        assert _wait(client)["hash_cache"] == {"reused": 1, "read": 1}
        client.post("/api/manifest/export/start", params={"full": "true"})
        assert _wait(client)["hash_cache"] == {"reused": 0, "read": 2}


def test_a_changed_file_with_the_same_size_and_time_is_still_reread_after_a_touch(tmp_path):
    path = tmp_path / "f.bin"
    path.write_bytes(b"one")
    cache = HashCache(tmp_path / "cache.json")
    first = cache.digest(path)
    stat = path.stat()
    path.write_bytes(b"two")
    # NTFS keeps file times in 100 ns steps, so a 1 ns bump would round away there. One second shows on every file system.
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    assert cache.digest(path) == _hash_file(path) != first


def test_a_damaged_cache_is_ignored(tmp_path):
    (tmp_path / "cache.json").write_text("{not json", encoding="utf-8")
    cache = HashCache(tmp_path / "cache.json")
    path = tmp_path / "f.bin"
    path.write_bytes(b"x")
    assert cache.digest(path) == _hash_file(path)
    cache.save()
    assert json.loads((tmp_path / "cache.json").read_text(encoding="utf-8"))["format"] == HashCache.FORMAT


def test_cancel_stops_a_running_export(tmp_path):
    cancel = threading.Event()
    cancel.set()
    path = tmp_path / "f.bin"
    path.write_bytes(b"x" * 10)
    try:
        _hash_file(path, cancel)
    except InterruptedError:
        pass
    else:
        raise AssertionError("expected the hash to stop")


def test_the_old_one_call_export_still_works(tmp_path):
    app, _folder = _app_with_files(tmp_path)
    with TestClient(app, headers=AUTH) as client:
        body = client.post("/api/manifest/export").json()
        assert body["file_count"] == 2 and body["signing"]["status"] == "signed"
