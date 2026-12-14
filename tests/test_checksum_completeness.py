"""A download only passes when every selected file that upstream lists with a digest is on disk."""

import hashlib

from app.checksums import checksum_outcome, verify_item
from app.main import create_app
from tests.conftest import make_config

WEIGHTS = b"weights"
TOKENIZER = b'{"tokens": []}'
WEIGHTS_SHA = hashlib.sha256(WEIGHTS).hexdigest()
TOKENIZER_SHA = hashlib.sha256(TOKENIZER).hexdigest()
ITEM = {"id": "hf-x", "method": "hf_snapshot", "src": "acme/model", "relpath": "01-llms/model", "include": [], "exclude": []}


def _tree(*names):
    rows = {
        "README.md": {"type": "file", "path": "README.md", "oid": "1" * 40, "size": 10},
        "model.safetensors": {"type": "file", "path": "model.safetensors", "size": len(WEIGHTS), "lfs": {"sha256": WEIGHTS_SHA, "size": len(WEIGHTS)}},
        "tokenizer.json": {"type": "file", "path": "tokenizer.json", "size": len(TOKENIZER), "lfs": {"sha256": TOKENIZER_SHA, "size": len(TOKENIZER)}},
        "original/consolidated.pth": {"type": "file", "path": "original/consolidated.pth", "size": 5, "lfs": {"sha256": "c" * 64, "size": 5}},
    }

    def fetch(url, token=None):
        if "/tree/" in url:
            return [rows[name] for name in names]
        return {}

    return fetch


def _write(base, files):
    folder = base / "01-llms" / "model"
    folder.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    return folder


def test_one_match_and_one_missing_lfs_file_is_incomplete():
    outcome = checksum_outcome({"files": [{"path": "a", "status": "match"}, {"path": "b", "status": "source_ready"}]})
    assert outcome["ok"] is False and outcome["status"] == "incomplete"
    assert [row["path"] for row in outcome["missing"]] == ["b"]


def test_no_digests_still_completes_as_unverified():
    outcome = checksum_outcome({"files": [{"status": "local_only"}, {"status": "unknown"}]})
    assert outcome == {"ok": True, "status": "unverified", "mismatches": [], "missing": [], "matches": []}


def test_snapshot_missing_tokenizer_fails(tmp_path):
    _write(tmp_path, {"model.safetensors": WEIGHTS, "README.md": b"hi"})
    report = verify_item(ITEM, str(tmp_path), _tree("README.md", "model.safetensors", "tokenizer.json"), compute_local=True)
    assert report["outcome"] == "incomplete"
    outcome = checksum_outcome(report)
    assert not outcome["ok"] and [row["path"] for row in outcome["missing"]] == ["tokenizer.json"]


def test_full_snapshot_verifies(tmp_path):
    _write(tmp_path, {"model.safetensors": WEIGHTS, "tokenizer.json": TOKENIZER, "README.md": b"hi"})
    report = verify_item(ITEM, str(tmp_path), _tree("README.md", "model.safetensors", "tokenizer.json"), compute_local=True)
    assert report["outcome"] == "verified"


def test_a_missing_small_file_without_a_digest_does_not_fail(tmp_path):
    _write(tmp_path, {"model.safetensors": WEIGHTS})
    report = verify_item(ITEM, str(tmp_path), _tree("README.md", "model.safetensors"), compute_local=True)
    assert checksum_outcome(report)["status"] == "verified"


def test_excluded_files_are_not_owed(tmp_path):
    _write(tmp_path, {"model.safetensors": WEIGHTS})
    item = {**ITEM, "exclude": ["original/*"]}
    report = verify_item(item, str(tmp_path), _tree("model.safetensors", "original/consolidated.pth"), compute_local=True)
    assert [row["path"] for row in report["files"]] == ["model.safetensors"]
    assert report["outcome"] == "verified"


def test_include_list_limits_what_is_owed(tmp_path):
    _write(tmp_path, {"model.safetensors": WEIGHTS})
    item = {**ITEM, "include": ["*.safetensors"]}
    report = verify_item(item, str(tmp_path), _tree("model.safetensors", "tokenizer.json"), compute_local=True)
    assert report["outcome"] == "verified"


def _queue(tmp_path, clock, disk, fetch, **settings):
    app = create_app(
        make_config(
            tmp_path,
            clock=clock,
            disk=disk,
            fake_polls=1,
            checksum_fetch=fetch,
            settings={"checksum_max_retries": 1, "max_concurrent": 1, "auto_verify_checksums": True, **settings},
        )
    )
    return app, app.state.queue


def _drain(queue, clock, rounds=12):
    for _ in range(rounds):
        clock.advance(seconds=30)
        queue.tick()


def test_queue_retries_an_incomplete_snapshot_then_fails_without_deleting(tmp_path, clock, disk):
    fetch = _tree("README.md", "model.safetensors")
    app, queue = _queue(tmp_path, clock, disk, fetch)
    item = app.state.catalog.get("s01-001", [])
    assert item["method"] == "hf_snapshot"
    queue.enqueue(["s01-001"], confirm_space=True)
    _drain(queue, clock)
    record = queue.state.record("s01-001")
    assert record["status"] == "failed"
    assert record["checksum_status"] == "incomplete"
    assert record["checksum_retries"] == 1
    assert "model.safetensors" in record["error"]
    logs = queue.logs("s01-001")
    assert any("Re-queued after missing files (1 of 1)" in line for line in logs)
    assert any("Completion was blocked" in line for line in logs)
    # The fake download wrote a README into the folder. Nothing that arrived was deleted.
    assert (tmp_path / "nas" / item["relpath"] / "README.txt").is_file()
    assert any(event["event"] == "item_failed" for event in app.state.notifications.events)


def test_retrying_by_hand_resets_the_check_counter(tmp_path, clock, disk):
    app, queue = _queue(tmp_path, clock, disk, _tree("README.md", "model.safetensors"), checksum_max_retries=0)
    queue.enqueue(["s01-001"], confirm_space=True)
    _drain(queue, clock)
    assert queue.state.record("s01-001")["status"] == "failed"
    queue.retry("s01-001")
    assert queue.state.record("s01-001")["checksum_retries"] == 0


def test_an_unreachable_archive_folder_does_not_count_as_complete(tmp_path, clock, disk):
    app, queue = _queue(tmp_path, clock, disk, _tree("README.md"), checksum_max_retries=0)
    item = app.state.catalog.get("s01-001", [])
    queue.state.update_record("s01-001", status="verifying")
    queue.state.base_dir = str(tmp_path / "gone")
    result = queue._check_checksums(item)
    assert result.get("local") and "could not be reached" in result["error"]
    queue._apply_verification("s01-001", result)
    record = queue.state.record("s01-001")
    assert record["status"] == "failed" and record["checksum_status"] == "error"


def test_a_crashed_hasher_fails_the_item_instead_of_completing(tmp_path, clock, disk):
    app, queue = _queue(tmp_path, clock, disk, _tree("README.md"))
    item = app.state.catalog.get("s01-001", [])
    queue.state.update_record("s01-001", status="verifying")

    def boom(_item):
        raise RuntimeError("disk read failed")

    queue._check_checksums = boom
    queue._background_finish("s01-001", item, True)
    record = queue.state.record("s01-001")
    assert record["status"] == "failed"
    assert record["checksum_status"] == "error"
    assert "not marked complete" in record["error"]


def test_a_dangerous_pickle_blocks_completion_when_the_policy_says_so(tmp_path, clock, disk):
    policy = {"block_pickle": True}
    app, queue = _queue(tmp_path, clock, disk, _tree("README.md"), policy=policy)
    queue.state.update_record("s01-001", status="verifying", pickle_scan="dangerous")
    queue._complete_unless_blocked("s01-001")
    record = queue.state.record("s01-001")
    assert record["status"] == "failed" and record["policy_blocked"] == "pickle"


def test_a_new_archive_stops_a_dangerous_pickle_by_default(tmp_path, clock, disk):
    app, queue = _queue(tmp_path, clock, disk, _tree("README.md"))
    queue.state.update_record("s01-001", status="verifying", pickle_scan="dangerous")
    queue._complete_unless_blocked("s01-001")
    record = queue.state.record("s01-001")
    assert record["status"] == "failed" and record["policy_blocked"] == "pickle"


def test_a_dangerous_pickle_still_completes_in_a_pre_v9_archive_or_when_allowed(tmp_path, clock, disk):
    # A policy saved before v9 has no block_unsafe_pickle key, so it keeps working as it did.
    app, queue = _queue(tmp_path, clock, disk, _tree("README.md"), policy={"block_pickle": False})
    queue.state.update_record("s01-001", status="verifying", pickle_scan="dangerous")
    queue._complete_unless_blocked("s01-001")
    assert queue.state.record("s01-001")["status"] == "completed"
    (tmp_path / "b").mkdir()
    app, queue = _queue(tmp_path / "b", clock, disk, _tree("README.md"), policy={"block_pickle": True, "allow_ids": ["s01-001"]})
    queue.state.update_record("s01-001", status="verifying", pickle_scan="dangerous")
    queue._complete_unless_blocked("s01-001")
    assert queue.state.record("s01-001")["status"] == "completed"


def _blob_tree(*names):
    rows = {
        "model.safetensors": {"type": "file", "path": "model.safetensors", "size": len(WEIGHTS), "lfs": {"sha256": WEIGHTS_SHA, "size": len(WEIGHTS)}},
        "config.json": {"type": "file", "path": "config.json", "oid": "2" * 40, "size": 2},
        "LICENSE.md": {"type": "file", "path": "LICENSE.md", "oid": "3" * 40, "size": 4},
        "README.md": {"type": "file", "path": "README.md", "oid": "1" * 40, "size": 10},
    }

    def fetch(url, token=None):
        if "/tree/" in url:
            return [rows[name] for name in names]
        return {}

    return fetch


def test_a_missing_config_with_only_a_blob_id_fails_the_item(tmp_path):
    _write(tmp_path, {"model.safetensors": WEIGHTS, "README.md": b"x"})
    report = verify_item(ITEM, str(tmp_path), _blob_tree("model.safetensors", "config.json", "README.md"), compute_local=True)
    outcome = checksum_outcome(report)
    assert outcome["status"] == "incomplete" and not outcome["ok"]
    assert [row["path"] for row in outcome["missing"]] == ["config.json"]


def test_a_missing_license_fails_but_a_missing_readme_does_not(tmp_path):
    _write(tmp_path, {"model.safetensors": WEIGHTS, "config.json": b"{}"})
    missing_license = verify_item(ITEM, str(tmp_path), _blob_tree("model.safetensors", "config.json", "LICENSE.md"), compute_local=True)
    assert checksum_outcome(missing_license)["status"] == "incomplete"
    missing_readme = verify_item(ITEM, str(tmp_path), _blob_tree("model.safetensors", "config.json", "README.md"), compute_local=True)
    assert checksum_outcome(missing_readme)["status"] == "verified"


def test_sidecars_on_disk_pass_without_a_digest(tmp_path):
    _write(tmp_path, {"model.safetensors": WEIGHTS, "config.json": b"{}", "LICENSE.md": b"MIT"})
    report = verify_item(ITEM, str(tmp_path), _blob_tree("model.safetensors", "config.json", "LICENSE.md"), compute_local=True)
    assert checksum_outcome(report)["status"] == "verified"
