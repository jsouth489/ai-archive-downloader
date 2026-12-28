"""Space per item, deleting an item's files, and pruning files that upstream removed."""

import os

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


def test_delete_refuses_a_folder_other_items_share(tmp_path):
    _write(tmp_path, "01-llms/small", ["a.bin"])
    other = {**ITEM, "id": "inner", "relpath": "01-llms/small/inner"}
    assert [row["id"] for row in sharing_items(ITEM, [ITEM, other])] == ["inner"]
    try:
        delete_item_files(str(tmp_path), ITEM, [ITEM, other])
    except ValueError as exc:
        assert "Other items" in str(exc)
    else:
        raise AssertionError("shared folder was deleted")
    assert (tmp_path / "01-llms" / "small" / "a.bin").exists()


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
