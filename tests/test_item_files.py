"""Space per item, deleting an item's files, and pruning files that upstream removed."""

import os
from pathlib import Path

from fastapi.testclient import TestClient

from app.item_files import delete_item_files, item_space, prune_files, sharing_items
from app.main import create_app
from tests.conftest import AUTH, make_config
from tests.test_upstream_diff import GIT_ITEM, ITEM, OLD, TREES, hub


def _client(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, fake_polls=1, checksum_fetch=hub(TREES), settings={"auto_verify_checksums": False}))
    app.state.custom.add_item(ITEM)
    return app, TestClient(app, headers=AUTH)


def _write(base, rel, names):
    root = base / rel
    root.mkdir(parents=True, exist_ok=True)
    for name in names:
        (root / name).write_text("abcd")
    return root


def test_space_counts_files_and_side_files(tmp_path):
    root = _write(tmp_path, "01-llms/small", ["a.bin", "b.bin"])
    (tmp_path / "01-llms" / "small.partial").write_text("12")
    space = item_space(str(tmp_path), ITEM)
    assert space["bytes"] == 10 and space["files"] == 2 and space["measured"] is True and space["exists"] is True
    assert space["path"].endswith("small")
    assert item_space(str(tmp_path), {**ITEM, "relpath": "nothing/here"})["exists"] is False
    assert root.exists()


def test_delete_refuses_identical_shared_ownership(tmp_path):
    _write(tmp_path, "01-llms/small", ["a.bin"])
    other = {**ITEM, "id": "twin", "name": "Twin copy", "relpath": "01-llms/small"}
    assert [row["id"] for row in sharing_items(ITEM, [ITEM, other])] == ["twin"]
    try:
        delete_item_files(str(tmp_path), ITEM, [ITEM, other])
    except ValueError as exc:
        assert "Other items" in str(exc)
    else:
        raise AssertionError("shared folder was deleted")
    assert (tmp_path / "01-llms" / "small" / "a.bin").exists()


PARENT = {
    **ITEM,
    "id": "llama-src",
    "name": "llama.cpp source",
    "method": "git",
    "relpath": "09-runtimes/llama.cpp",
}
CHILD = {
    **ITEM,
    "id": "llama-zip",
    "name": "llama.cpp Windows zip",
    "method": "http",
    "relpath": "09-runtimes/llama.cpp/llama-b13171-bin-win-cpu-x64.zip",
}


def test_nested_child_is_not_shared_ownership(tmp_path):
    parent_dir = tmp_path / "09-runtimes" / "llama.cpp"
    parent_dir.mkdir(parents=True)
    (parent_dir / "README.md").write_text("src")
    (parent_dir / "llama-b13171-bin-win-cpu-x64.zip").write_text("zip!")
    assert sharing_items(PARENT, [PARENT, CHILD]) == []
    assert sharing_items(CHILD, [PARENT, CHILD]) == []


def test_delete_parent_keeps_nested_child_files(tmp_path):
    parent_dir = tmp_path / "09-runtimes" / "llama.cpp"
    parent_dir.mkdir(parents=True)
    (parent_dir / "README.md").write_text("src!")
    (parent_dir / "ggml.c").write_text("code")
    child = parent_dir / "llama-b13171-bin-win-cpu-x64.zip"
    child.write_text("zip!")
    (parent_dir / "llama-b13171-bin-win-cpu-x64.zip.partial").write_text("part")
    (tmp_path / "09-runtimes" / "llama.cpp.partial").write_text("p")
    result = delete_item_files(str(tmp_path), PARENT, [PARENT, CHILD])
    assert result["files"] >= 2
    assert not (parent_dir / "README.md").exists()
    assert not (parent_dir / "ggml.c").exists()
    assert child.exists() and child.read_text() == "zip!"
    assert (parent_dir / "llama-b13171-bin-win-cpu-x64.zip.partial").exists()
    assert parent_dir.is_dir()
    assert not (tmp_path / "09-runtimes" / "llama.cpp.partial").exists()


def test_delete_child_leaves_parent_files(tmp_path):
    parent_dir = tmp_path / "09-runtimes" / "llama.cpp"
    parent_dir.mkdir(parents=True)
    (parent_dir / "README.md").write_text("src!")
    child = parent_dir / "llama-b13171-bin-win-cpu-x64.zip"
    child.write_text("zip!")
    Path(str(child) + ".partial").write_text("xx")
    Path(str(child) + ".partial.validator").write_text("v")
    result = delete_item_files(str(tmp_path), CHILD, [PARENT, CHILD])
    assert result["files"] == 1
    assert not child.exists()
    assert not Path(str(child) + ".partial").exists()
    assert not Path(str(child) + ".partial.validator").exists()
    assert (parent_dir / "README.md").exists()
    assert parent_dir.is_dir()


def test_delete_parent_skips_nested_child_directory(tmp_path):
    parent_dir = tmp_path / "09-runtimes" / "llama.cpp"
    child_dir = parent_dir / "vendor-kit"
    child_dir.mkdir(parents=True)
    (parent_dir / "README.md").write_text("src")
    (child_dir / "tool.bin").write_text("kit!")
    child = {**CHILD, "id": "llama-kit", "relpath": "09-runtimes/llama.cpp/vendor-kit"}
    delete_item_files(str(tmp_path), PARENT, [PARENT, child])
    assert not (parent_dir / "README.md").exists()
    assert (child_dir / "tool.bin").read_text() == "kit!"


def test_delete_does_not_follow_symlinks_out_of_the_archive(tmp_path):
    parent_dir = tmp_path / "09-runtimes" / "llama.cpp"
    parent_dir.mkdir(parents=True)
    (parent_dir / "README.md").write_text("src")
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.bin"
    secret.write_text("keep-me")
    if hasattr(os, "symlink"):
        try:
            os.symlink(secret, parent_dir / "linked.bin")
            os.symlink(outside, parent_dir / "linked-dir")
        except OSError:
            pass
    delete_item_files(str(tmp_path), PARENT, [PARENT])
    assert secret.exists() and secret.read_text() == "keep-me"
    assert outside.exists()


def test_delete_refuses_a_path_outside_the_archive(tmp_path):
    base = tmp_path / "nas"
    base.mkdir()
    (tmp_path / "keep.txt").write_text("x")
    for rel in ("..", "../keep.txt", ""):
        try:
            delete_item_files(str(base), {**ITEM, "relpath": rel}, [])
        except ValueError:
            pass
        else:
            raise AssertionError(rel)
    assert (tmp_path / "keep.txt").exists()


def test_delete_removes_the_folder_and_side_files(tmp_path):
    _write(tmp_path, "01-llms/small/sub", ["a.bin"])
    (tmp_path / "01-llms" / "small.download-complete.json").write_text("{}")
    result = delete_item_files(str(tmp_path), ITEM, [ITEM])
    assert result == {"freed_bytes": 6, "files": 1}  # the folder file plus the side file
    assert not (tmp_path / "01-llms" / "small").exists()
    assert not (tmp_path / "01-llms" / "small.download-complete.json").exists()


def test_prune_only_touches_allowed_regular_files(tmp_path):
    root = _write(tmp_path, "01-llms/small", ["old.txt", "keep.txt"])
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    if hasattr(os, "symlink"):
        try:
            os.symlink(outside, root / "link.txt")
        except OSError:
            pass
    allowed = {"old.txt", "link.txt", "../outside.txt"}
    result = prune_files(str(tmp_path), ITEM, ["old.txt", "keep.txt", "link.txt", "../outside.txt"], allowed)
    assert result["removed"] == 1 and result["freed_bytes"] == 4
    assert {"keep.txt", "../outside.txt"} <= set(result["skipped"])
    assert not (root / "old.txt").exists() and (root / "keep.txt").exists() and outside.exists()


def test_delete_route_needs_confirm_and_forgets_the_record(tmp_path, clock, disk):
    app, client = _client(tmp_path, clock, disk)
    _write(tmp_path / "nas", "01-llms/small", ["config.json"])
    app.state.state.update_record("custom-hf", status="completed", resolved_revision=OLD)
    assert client.get("/api/items/custom-hf/space").json()["files"] == 1
    preview = client.get("/api/items/custom-hf/delete-preview").json()
    assert preview["name"]
    assert preview["bytes"] == 4
    bad = client.post("/api/items/custom-hf/delete-files", json={"confirm": False})
    assert bad.status_code == 400 and "Confirm delete" in bad.json()["detail"]
    assert "item id" not in bad.json()["detail"].lower()
    assert (tmp_path / "nas" / "01-llms" / "small" / "config.json").exists()
    done = client.post("/api/items/custom-hf/delete-files", json={"confirm": True})
    assert done.status_code == 200 and done.json()["files"] == 1
    assert not (tmp_path / "nas" / "01-llms" / "small").exists()
    assert app.state.state.record("custom-hf")["status"] == "not_started"


def test_delete_route_refuses_while_downloading(tmp_path, clock, disk):
    app, client = _client(tmp_path, clock, disk)
    app.state.state.update_record("custom-hf", status="downloading")
    response = client.post("/api/items/custom-hf/delete-files", json={"confirm": True})
    assert response.status_code == 400 and "Cancel it first" in response.json()["detail"]


def test_prune_route_deletes_only_what_the_fresh_diff_lists(tmp_path, clock, disk):
    app, client = _client(tmp_path, clock, disk)
    root = _write(tmp_path / "nas", "01-llms/small", ["config.json", "model.safetensors", "old.txt"])
    app.state.state.update_record("custom-hf", status="completed", resolved_revision=OLD)
    result = client.post("/api/items/custom-hf/prune", json={"paths": ["old.txt", "config.json"]}).json()
    assert result["removed"] == 1 and result["skipped"] == ["config.json"]
    assert not (root / "old.txt").exists() and (root / "config.json").exists()
    assert client.post("/api/items/custom-hf/prune", json={"paths": []}).status_code == 400


def test_prune_route_refuses_git(tmp_path, clock, disk):
    app, client = _client(tmp_path, clock, disk)
    app.state.custom.add_item(GIT_ITEM)
    response = client.post("/api/items/custom-git/prune", json={"paths": ["old.py"]})
    assert response.status_code == 400 and "git pull" in response.json()["detail"]
