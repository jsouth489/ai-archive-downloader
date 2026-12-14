"""Setup check before downloads: tools, gated terms, FAT32, and free space that cannot be measured."""

from fastapi.testclient import TestClient

from app.disk import MutableDisk
from app.fs_type import from_mount_table, is_fat, parse_mac_mount
from app.main import create_app
from app.setup_check import setup_check
from tests.conftest import AUTH, make_config

GOOD = {"ok": True, "fix": ""}


def _prereqs(**overrides):
    base = {name: dict(GOOD) for name in ("hf", "git", "git_lfs", "curl", "docker")}
    base["hf_login"] = {"ok": True}
    base.update(overrides)
    return base


def _item(item_id, method="hf_snapshot", gb=1.0, **extra):
    return {"id": item_id, "name": item_id, "method": method, "src": "org/" + item_id, "size_bytes_est": int(gb * 1e9), **extra}


def test_mount_table_picks_the_longest_matching_mount():
    table = [("/", "ext4"), ("/mnt", "nfs"), ("/mnt/usb stick", "vfat")]
    assert from_mount_table("/mnt/usb stick/models", table) == "vfat"
    assert from_mount_table("/mnt/nas", table) == "nfs"
    assert from_mount_table("/home/joe", table) == "ext4"
    assert from_mount_table("/mnt/usb", table) == "nfs"


def test_mac_mount_output_is_read():
    out = "/dev/disk3s1 on / (apfs, sealed, local)\n/dev/disk4s1 on /Volumes/MY USB (msdos, local, nodev, nosuid)\n"
    rows = parse_mac_mount(out)
    assert ("/Volumes/MY USB", "msdos") in rows
    assert is_fat("msdos") and is_fat("FAT32") and not is_fat("exfat") and not is_fat(None)


def test_nothing_to_fix_is_ok():
    result = setup_check([_item("a")], {}, _prereqs(), "/x", fs_probe=lambda _: "ext4")
    assert result["ok"] and result["problems"] == [] and result["file_system"] == "ext4"


def test_missing_tool_only_counts_for_methods_in_the_selection():
    items = [_item("a", method="http")]
    prereqs = _prereqs(hf={"ok": False, "fix": "pip install hf"}, docker={"ok": False, "fix": "get docker"})
    assert setup_check(items, {}, prereqs, "/x", fs_probe=lambda _: None)["ok"]
    items.append(_item("b", method="docker"))
    result = setup_check(items, {}, prereqs, "/x", fs_probe=lambda _: None)
    assert not result["ok"]
    assert [row["tool"] for row in result["missing_tools"]] == ["docker"]
    assert "Docker is not installed" in result["problems"][0]


def test_missing_git_lfs_is_a_note_not_a_stop():
    result = setup_check([_item("g", method="git")], {}, _prereqs(git_lfs={"ok": False, "fix": "lfs"}), "/x", fs_probe=lambda _: None)
    assert result["ok"] and any("Git LFS" in note for note in result["notes"])


def test_gated_items_need_a_sign_in():
    items = [_item("gate", gated=True), _item("open")]
    signed_out = setup_check(items, {}, _prereqs(hf_login={"ok": False}), "/x", fs_probe=lambda _: None)
    assert not signed_out["ok"]
    assert signed_out["gated"] == [{"id": "gate", "name": "gate", "page_url": "https://huggingface.co/org/gate"}]
    signed_in = setup_check(items, {}, _prereqs(), "/x", fs_probe=lambda _: None)
    assert signed_in["ok"] and any("accepted their terms" in note for note in signed_in["notes"])


def test_fat32_warns_only_for_files_that_can_be_too_big():
    small = setup_check([_item("s", gb=2)], {}, _prereqs(), "/x", fs_probe=lambda _: "vfat")
    assert small["ok"] and small["fat32"]
    big = setup_check([_item("b", gb=9)], {}, _prereqs(), "/x", fs_probe=lambda _: "vfat")
    assert not big["ok"] and "FAT32" in big["problems"][0]


def test_finished_and_manual_items_are_left_out():
    items = [_item("done", method="docker"), _item("hand", method="manual", gated=True)]
    records = {"done": {"status": "completed"}}
    result = setup_check(items, records, _prereqs(docker={"ok": False}, hf_login={"ok": False}), "/x", fs_probe=lambda _: "vfat")
    assert result["ok"] and result["item_count"] == 0


def test_route_reads_a_starter_pack(tmp_path):
    client = TestClient(create_app(make_config(tmp_path)))
    packs = client.get("/api/starter-packs", headers=AUTH).json()["packs"]
    response = client.get("/api/setup/check", params={"starter_id": packs[0]["id"]}, headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["item_count"] > 0 and "problems" in body and "file_system" in body
    assert client.get("/api/setup/check", params={"starter_id": "nope"}, headers=AUTH).status_code == 404


def test_free_space_that_cannot_be_measured_asks_first(tmp_path):
    client = TestClient(create_app(make_config(tmp_path, disk=MutableDisk(None))))
    item_id = "s08-007"
    refused = client.post("/api/queue", json={"item_ids": [item_id]}, headers=AUTH)
    assert refused.status_code == 409
    assert refused.json()["detail"]["preflight"]["unmeasured"] is True
    assert "could not be measured" in refused.json()["detail"]["message"]
    queued = client.post("/api/queue", json={"item_ids": [item_id], "confirm_space": True}, headers=AUTH)
    assert queued.status_code == 200 and item_id in queued.json()["queued"]
