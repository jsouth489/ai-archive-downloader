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


def test_unsupported_methods_are_refused(tmp_path):
    with pytest.raises(DiffError):
        diff_item({**ITEM, "method": "pip"}, {}, str(tmp_path), hub(TREES))
    with pytest.raises(DiffError):
        diff_item({**ITEM, "method": "http", "download_url": "https://example.com/tool.zip"}, {}, str(tmp_path), hub(TREES))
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


GIT_OLD = "1" * 40
GIT_NEW = "2" * 40
GIT_ITEM = {
    "id": "custom-git", "name": "Tool repo", "suite": 10, "tier": "opt", "kind": "git", "method": "git",
    "src": "acme/tool", "license": "MIT", "gb": 0.001, "size_bytes_est": 10, "note": "", "include": [], "exclude": [],
    "relpath": "02-tools/tool",
}


def github(responses):
    def fetch(url, token=None):
        if url in responses:
            return responses[url]
        raise AssertionError(url)

    return fetch


GIT_API = {
    "https://api.github.com/repos/acme/tool/commits/HEAD": {"sha": GIT_NEW},
    f"https://api.github.com/repos/acme/tool/compare/{GIT_OLD}...{GIT_NEW}": {
        "total_commits": 2,
        "commits": [
            {"sha": "a" * 40, "commit": {"message": "Fix the parser\n\nLonger body"}},
            {"sha": "b" * 40, "commit": {"message": "Add a CLI flag"}},
        ],
        "files": [{"filename": "src/cli.py", "status": "added"}, {"filename": "src/parse.py", "status": "modified"}, {"filename": "old.py", "status": "removed"}],
    },
}


def test_git_diff_lists_commits_without_downloading(tmp_path):
    (tmp_path / "02-tools" / "tool" / ".git").mkdir(parents=True)
    result = diff_item(GIT_ITEM, {"resolved_revision": GIT_OLD}, str(tmp_path), github(GIT_API))
    assert result["method"] == "git" and result["latest_revision"] == GIT_NEW and not result["up_to_date"]
    assert [row["subject"] for row in result["commits"]] == ["Fix the parser", "Add a CLI flag"]
    assert [row["path"] for row in result["added"]] == ["src/cli.py"] and [row["path"] for row in result["removed"]] == ["old.py"]
    assert update_plan(result) == {"method": "git", "revision": GIT_NEW, "include": [], "files": 2, "bytes": 0, "fetch": True}
    same = diff_item(GIT_ITEM, {"resolved_revision": GIT_NEW}, str(tmp_path), github(GIT_API))
    assert same["up_to_date"] and same["commits"] == []


def test_git_apply_fetches_and_checks_out_the_reviewed_commit(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, fake_polls=1, checksum_fetch=github(GIT_API), settings={"auto_verify_checksums": False}))
    app.state.custom.add_item(GIT_ITEM)
    client = TestClient(app, headers=AUTH)
    app.state.state.update_record("custom-git", status="completed", resolved_revision=GIT_OLD)
    diff = client.post("/api/items/custom-git/diff").json()
    assert diff["commits_total"] == 2
    queued = client.post("/api/items/custom-git/apply-update", json={"revision": GIT_NEW, "confirm_space": True}).json()
    assert queued["queued"] == ["custom-git"]
    started = []
    original = app.state.queue.downloader.start

    def spy(spec, limiter, token):
        started.append(spec)
        return original(spec, limiter, token)

    app.state.queue.downloader.start = spy
    for _ in range(8):
        app.state.queue.tick()
    record = app.state.state.record("custom-git")
    assert started[0].revision == GIT_NEW and started[0].method == "git"
    assert record["status"] == "completed" and record["resolved_revision"] == GIT_NEW and not record.get("update_plan")


def test_git_apply_refuses_a_pinned_clone(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, fake_polls=1, checksum_fetch=github(GIT_API)))
    app.state.custom.add_item(GIT_ITEM)
    client = TestClient(app, headers=AUTH)
    app.state.state.update_record("custom-git", status="completed", resolved_revision=GIT_OLD, pinned_revision=GIT_OLD)
    response = client.post("/api/items/custom-git/apply-update", json={"revision": GIT_NEW})
    assert response.status_code == 400 and "Unpin" in response.json()["detail"]


REL_ITEM = {
    "id": "custom-rel", "name": "Tool zip", "suite": 10, "tier": "opt", "kind": "web", "method": "http",
    "src": "https://github.com/acme/tool/releases/tag/v1.0", "license": "MIT", "gb": 0.001, "size_bytes_est": 10,
    "note": "", "include": [], "exclude": [], "relpath": "02-tools/tool.zip",
    "download_url": "https://github.com/acme/tool/releases/download/v1.0/tool.zip",
}


def release(tag, digest, size=20, name="tool.zip"):
    return {"https://api.github.com/repos/acme/tool/releases/latest": {
        "tag_name": tag,
        "assets": [{"name": name, "size": size, "digest": digest, "browser_download_url": f"https://github.com/acme/tool/releases/download/{tag}/{name}"}],
    }}


def test_release_file_diff_compares_tag_and_digest(tmp_path):
    (tmp_path / "02-tools").mkdir()
    (tmp_path / "02-tools" / "tool.zip").write_bytes(b"x")
    same = diff_item(REL_ITEM, {}, str(tmp_path), github(release("v1.0", "sha256:" + "a" * 64)))
    assert same["method"] == "http" and same["up_to_date"]
    newer = diff_item(REL_ITEM, {"asset_digest": "sha256:" + "a" * 64}, str(tmp_path), github(release("v1.1", "sha256:" + "b" * 64)))
    assert [row["path"] for row in newer["changed"]] == ["tool.zip"] and newer["release_tag"] == "v1.1"
    plan = update_plan(newer)
    assert plan["url"] == "https://github.com/acme/tool/releases/download/v1.1/tool.zip" and plan["fetch"] is True
    replaced = diff_item(REL_ITEM, {"asset_digest": "sha256:" + "a" * 64}, str(tmp_path), github(release("v1.0", "sha256:" + "c" * 64)))
    assert replaced["changed"] and "same tag" in replaced["note"]
    gone = diff_item(REL_ITEM, {}, str(tmp_path), github(release("v2.0", "sha256:" + "d" * 64, name="other.zip")))
    assert gone["files_to_fetch"] == 0 and "no file named tool.zip" in gone["note"]


def test_release_apply_downloads_the_new_asset_address(tmp_path, clock, disk):
    fetch = github(release("v1.1", "sha256:" + "b" * 64))
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, fake_polls=1, checksum_fetch=fetch, settings={"auto_verify_checksums": False}))
    app.state.custom.add_item(REL_ITEM)
    client = TestClient(app, headers=AUTH)
    app.state.state.update_record("custom-rel", status="completed", asset_digest="sha256:" + "a" * 64)
    diff = client.post("/api/items/custom-rel/diff").json()
    queued = client.post("/api/items/custom-rel/apply-update", json={"revision": diff["latest_revision"], "confirm_space": True}).json()
    assert queued["queued"] == ["custom-rel"]
    started = []
    original = app.state.queue.downloader.start

    def spy(spec, limiter, token):
        started.append(spec)
        return original(spec, limiter, token)

    app.state.queue.downloader.start = spy
    for _ in range(8):
        app.state.queue.tick()
    record = app.state.state.record("custom-rel")
    assert started[0].url.endswith("/v1.1/tool.zip")
    assert record["status"] == "completed" and record["upstream_url"].endswith("/v1.1/tool.zip")
    assert record["asset_digest"] == "sha256:" + "b" * 64 and not record.get("update_plan")


DOCKER_ITEM = {
    "id": "custom-img", "name": "Tool image", "suite": 10, "tier": "opt", "kind": "docker", "method": "docker",
    "src": "acme/tool", "license": "MIT", "gb": 0.001, "size_bytes_est": 10, "note": "", "include": [], "exclude": [],
    "relpath": "03-images/tool.tar", "docker_image": "acme/tool:latest",
}
DOCKER_API = {"https://hub.docker.com/v2/repositories/acme/tool/tags/latest": {"digest": "sha256:" + "e" * 64}}


def test_docker_diff_compares_the_saved_digest(tmp_path, clock, disk):
    old = "sha256:" + "f" * 64
    result = diff_item(DOCKER_ITEM, {"resolved_revision": old}, str(tmp_path), github(DOCKER_API))
    assert result["method"] == "docker" and [row["path"] for row in result["changed"]] == ["acme/tool:latest"]
    assert update_plan(result) == {"method": "docker", "revision": "sha256:" + "e" * 64, "include": [], "files": 1, "bytes": 10, "fetch": True}
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, fake_polls=1, checksum_fetch=github(DOCKER_API), settings={"auto_verify_checksums": False}))
    app.state.custom.add_item(DOCKER_ITEM)
    client = TestClient(app, headers=AUTH)
    app.state.state.update_record("custom-img", status="completed", resolved_revision=old)
    queued = client.post("/api/items/custom-img/apply-update", json={"revision": "sha256:" + "e" * 64, "confirm_space": True}).json()
    assert queued["queued"] == ["custom-img"]
    started = []
    original = app.state.queue.downloader.start

    def spy(spec, limiter, token):
        started.append(spec)
        return original(spec, limiter, token)

    app.state.queue.downloader.start = spy
    app.state.queue.tick()
    assert started[0].revision == "sha256:" + "e" * 64
