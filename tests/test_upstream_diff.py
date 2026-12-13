"""Feature: review upstream changes, then download only what changed."""

from fnmatch import fnmatch

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.upstream_diff import DiffError, _escape, diff_item, update_plan
from tests.conftest import AUTH, make_config

OLD = "a" * 40
NEW = "b" * 40
ITEM = {
    "id": "custom-hf", "name": "Small model", "suite": 10, "tier": "opt", "kind": "hf", "method": "hf_snapshot",
    "src": "acme/small", "license": "MIT", "gb": 0.001, "size_bytes_est": 10, "note": "", "include": [], "exclude": [],
    "relpath": "01-llms/small",
}


def hub(trees):
    def fetch(url, token=None):
        if url == "https://huggingface.co/api/models/acme/small":
            return {"sha": NEW}
        for rev, rows in trees.items():
            if f"/tree/{rev}?" in url:
                return rows
        if "/revision/" in url:
            return {"sha": NEW}
        raise AssertionError(url)

    return fetch


TREES = {
    OLD: [
        {"path": "config.json", "oid": "c1", "size": 10},
        {"path": "model.safetensors", "size": 100, "lfs": {"sha256": "1" * 64, "size": 100}},
        {"path": "old.txt", "oid": "o1", "size": 3},
    ],
    NEW: [
        {"path": "config.json", "oid": "c1", "size": 10},
        {"path": "model.safetensors", "size": 120, "lfs": {"sha256": "2" * 64, "size": 120}},
        {"path": "tokenizer.json", "oid": "t1", "size": 7},
    ],
}


def _files(base, names):
    root = base / "01-llms" / "small"
    root.mkdir(parents=True, exist_ok=True)
    for name in names:
        (root / name).write_text("x")


def test_diff_reports_added_changed_removed_and_missing(tmp_path):
    _files(tmp_path, ["config.json", "model.safetensors", "old.txt"])
    result = diff_item(ITEM, {"resolved_revision": OLD}, str(tmp_path), hub(TREES))
    assert [row["path"] for row in result["added"]] == ["tokenizer.json"]
    assert [row["path"] for row in result["changed"]] == ["model.safetensors"]
    assert [row["path"] for row in result["removed"]] == ["old.txt"]
    assert result["missing"] == [] and result["bytes_to_fetch"] == 127 and not result["up_to_date"]
    plan = update_plan(result)
    assert plan == {"revision": NEW, "include": ["tokenizer.json", "model.safetensors"], "files": 2, "bytes": 127}


def test_up_to_date_and_missing_files(tmp_path):
    _files(tmp_path, ["config.json"])
    result = diff_item(ITEM, {"resolved_revision": NEW}, str(tmp_path), hub(TREES))
    assert [row["path"] for row in result["missing"]] == ["model.safetensors", "tokenizer.json"]
    _files(tmp_path, ["model.safetensors", "tokenizer.json"])
    assert diff_item(ITEM, {"resolved_revision": NEW}, str(tmp_path), hub(TREES))["up_to_date"]


def test_only_hugging_face_items(tmp_path):
    with pytest.raises(DiffError):
        diff_item({**ITEM, "method": "git"}, {}, str(tmp_path), hub(TREES))
    assert fnmatch("a[1]*.bin", _escape("a[1]*.bin")) and not fnmatch("a1x.bin", _escape("a[1]*.bin"))


def _client(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, fake_polls=1, checksum_fetch=hub(TREES), settings={"auto_verify_checksums": False}))
    app.state.custom.add_item(ITEM)
    return app, TestClient(app, headers=AUTH)


def test_apply_update_downloads_only_the_changes(tmp_path, clock, disk):
    app, client = _client(tmp_path, clock, disk)
    app.state.state.update_record("custom-hf", status="completed", resolved_revision=OLD)
    diff = client.post("/api/items/custom-hf/diff").json()
    assert diff["files_to_fetch"] == 3  # nothing is on disk yet, so config.json is missing too
    assert client.post("/api/items/custom-hf/apply-update", json={"revision": "c" * 40}).status_code == 409
    queued = client.post("/api/items/custom-hf/apply-update", json={"revision": NEW, "confirm_space": True}).json()
    assert queued["queued"] == ["custom-hf"]
    started = []
    original = app.state.queue.downloader.start

    def spy(spec, limiter, token):
        started.append(spec)
        return original(spec, limiter, token)

    app.state.queue.downloader.start = spy
    for _ in range(8):
        app.state.queue.tick()
    record = app.state.state.record("custom-hf")
    assert started[0].revision == NEW and "tokenizer.json" in started[0].include
    assert record["status"] == "completed" and record["resolved_revision"] == NEW
    assert not record.get("update_plan") and not record.get("pinned_revision") and record["drift"] is False


def test_pinned_items_must_be_unpinned_first(tmp_path, clock, disk):
    app, client = _client(tmp_path, clock, disk)
    app.state.state.update_record("custom-hf", status="completed", resolved_revision=OLD, pinned_revision=OLD)
    response = client.post("/api/items/custom-hf/apply-update", json={"revision": NEW})
    assert response.status_code == 400 and "Unpin" in response.json()["detail"]
