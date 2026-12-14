"""One writer per archive: a second copy, or a sync, never writes over a live one."""

import json
from datetime import UTC, datetime, timedelta

from app.archive_lock import LOCK_NAME, ArchiveLock
from app.state import StateStore


def _other(tmp_path, kind="app", host="other-pc", pid=4242, age=0):
    when = (datetime.now(UTC) - timedelta(seconds=age)).replace(microsecond=0).isoformat()
    (tmp_path / LOCK_NAME).write_text(json.dumps({"owner": "x", "kind": kind, "host": host, "pid": pid, "heartbeat": when}), encoding="utf-8")


def test_first_copy_takes_the_lock_and_release_removes_it(tmp_path):
    lock = ArchiveLock(host="this-pc", pid=1, alive=lambda pid: True)
    assert lock.acquire(str(tmp_path))
    assert (tmp_path / LOCK_NAME).exists()
    lock.release()
    assert not (tmp_path / LOCK_NAME).exists()


def test_a_live_lock_from_another_computer_blocks(tmp_path):
    _other(tmp_path)
    lock = ArchiveLock(host="this-pc", pid=1, alive=lambda pid: True)
    assert not lock.acquire(str(tmp_path))
    assert lock.status()["held_by_other"]
    assert "other-pc" in lock.message()


def test_a_sync_is_named_in_the_message(tmp_path):
    _other(tmp_path, kind="sync")
    lock = ArchiveLock(host="this-pc", pid=1, alive=lambda pid: True)
    lock.acquire(str(tmp_path))
    assert "nightly sync" in lock.message()


def test_a_stale_heartbeat_is_taken_over(tmp_path):
    _other(tmp_path, age=3600)
    lock = ArchiveLock(host="this-pc", pid=1, alive=lambda pid: True)
    assert lock.acquire(str(tmp_path))


def test_a_dead_process_on_this_computer_is_taken_over(tmp_path):
    _other(tmp_path, host="this-pc", pid=999)
    lock = ArchiveLock(host="this-pc", pid=1, alive=lambda pid: False)
    assert lock.acquire(str(tmp_path))


def test_a_live_process_on_this_computer_blocks(tmp_path):
    _other(tmp_path, host="THIS-PC", pid=999)
    lock = ArchiveLock(host="this-pc", pid=1, alive=lambda pid: True)
    assert not lock.acquire(str(tmp_path))


def test_the_same_process_is_reentrant(tmp_path):
    first = ArchiveLock(host="this-pc", pid=7, alive=lambda pid: True)
    second = ArchiveLock(host="this-pc", pid=7, alive=lambda pid: True)
    assert first.acquire(str(tmp_path))
    assert second.acquire(str(tmp_path))


def test_a_blocked_store_does_not_write_and_resumes_after_release(tmp_path):
    _other(tmp_path)
    store = StateStore(str(tmp_path))
    assert not store.writable
    assert "in use" in store.warning
    store.data["queue"] = ["mine"]
    store.save()
    assert not (tmp_path / "_archive_state.json").exists()
    (tmp_path / LOCK_NAME).unlink()
    store.archive_lock._last_beat = 0.0
    store.save()  # the lock comes back, and the state is read again before writing
    assert store.writable
    store.save()
    assert (tmp_path / "_archive_state.json").exists()


def test_a_blocked_queue_starts_nothing_and_the_snapshot_says_why(tmp_path):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.conftest import AUTH, make_config

    (tmp_path / "nas").mkdir()
    _other(tmp_path / "nas")
    app = create_app(make_config(tmp_path))
    queue = app.state.queue
    assert not queue.state.writable
    queue.state.data["queue"] = ["s01-001"]
    queue.tick()
    assert queue.state.data["items"].get("s01-001", {}).get("status") != "downloading"
    with TestClient(app, headers=AUTH) as client:
        snap = client.get("/api/snapshot").json()
    assert snap["archive_lock"]["held_by_other"]
    queue.shutdown()


def test_sync_exits_with_code_four_while_another_copy_holds_the_archive(tmp_path):
    from types import SimpleNamespace

    from app.cli import sync_with_config
    from tests.conftest import make_config

    (tmp_path / "nas").mkdir()
    _other(tmp_path / "nas")
    args = SimpleNamespace(no_download=False, export_manifest=False, max_hours=None)
    assert sync_with_config(make_config(tmp_path), args) == 4
