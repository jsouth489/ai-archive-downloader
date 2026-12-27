"""A damaged state file never stops the app: the backup is used, or the queue starts empty."""

import json

from app.state import StateStore
from app.util import atomic_write_json


def _store(tmp_path):
    return StateStore(str(tmp_path))


def test_save_keeps_a_backup_of_the_last_good_file(tmp_path):
    store = _store(tmp_path)
    store.data["queue"] = ["a"]
    store.save()
    store._last_backup = 0.0
    store.data["queue"] = ["a", "b"]
    store.save()
    backup = json.loads((tmp_path / "_archive_state.json.bak").read_text(encoding="utf-8"))
    assert backup["queue"] == ["a"]


def test_a_truncated_state_file_falls_back_to_the_backup(tmp_path):
    store = _store(tmp_path)
    store.data["queue"] = ["kept"]
    store.save()
    store._last_backup = 0.0
    store.save()
    path = tmp_path / "_archive_state.json"
    path.write_text(path.read_text(encoding="utf-8")[:40], encoding="utf-8")
    again = _store(tmp_path)
    assert again.data["queue"] == ["kept"]
    assert "backup was used" in again.warning
    assert (tmp_path / "_archive_state.json.damaged").exists()


def test_a_damaged_file_with_no_backup_starts_empty_and_keeps_the_copy(tmp_path):
    (tmp_path / "_archive_state.json").write_text('{"items": {', encoding="utf-8")
    store = _store(tmp_path)
    assert store.data["queue"] == []
    assert "no backup could be read" in store.warning
    assert (tmp_path / "_archive_state.json.damaged").read_text(encoding="utf-8") == '{"items": {'


def test_a_damaged_file_never_overwrites_the_good_backup(tmp_path):
    atomic_write_json(tmp_path / "_archive_state.json.bak", {"queue": ["good"], "items": {}})
    (tmp_path / "_archive_state.json").write_text("not json", encoding="utf-8")
    store = _store(tmp_path)
    store._last_backup = 0.0
    store.save()
    backup = json.loads((tmp_path / "_archive_state.json.bak").read_text(encoding="utf-8"))
    assert backup["queue"] == ["good"]


def test_a_state_file_that_is_not_an_object_counts_as_damaged(tmp_path):
    (tmp_path / "_archive_state.json").write_text("[]", encoding="utf-8")
    store = _store(tmp_path)
    assert store.warning and "damaged" in store.warning


def test_the_app_starts_with_a_damaged_state_file(tmp_path, clock, disk):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.conftest import make_config

    config = make_config(tmp_path, clock=clock, disk=disk)
    (tmp_path / "nas" / "_archive_state.json").write_text("{", encoding="utf-8")
    app = create_app(config)
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        assert "damaged" in app.state.state.warning


def _five_records(tmp_path):
    items = {f"m{n}": {"status": "completed", "bytes_done": n} for n in range(5)}
    atomic_write_json(tmp_path / "_archive_state.json", {"items": items, "queue": ["m9"], "settings": {"max_concurrent": 4}})
    atomic_write_json(tmp_path / "_archive_state.json.bak", {"items": items, "queue": ["m9"]})


def _break_reads(monkeypatch, name="_archive_state.json"):
    """Reads of the state file fail the way a share that dropped does, until the returned switch is turned off."""
    from pathlib import Path

    switch = {"broken": True}
    real = Path.read_text

    def read_text(self, *args, **kwargs):
        if switch["broken"] and self.name == name:
            raise OSError(5, "Input/output error", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(StateStore, "READ_RETRY_SECONDS", (0, 0))
    return switch


def test_a_failed_read_never_replaces_the_saved_queue(tmp_path, monkeypatch):
    _five_records(tmp_path)
    before = (tmp_path / "_archive_state.json").read_bytes()
    switch = _break_reads(monkeypatch)
    store = _store(tmp_path)
    assert not store.writable
    assert "Could not read archive state" in store.warning
    assert "state file cannot be read" in store.hold_reason()
    for _ in range(3):
        store._last_backup = 0.0
        store.save()
    assert (tmp_path / "_archive_state.json").read_bytes() == before
    switch["broken"] = False
    store.save()
    assert store.writable and store.warning is None
    saved = json.loads((tmp_path / "_archive_state.json").read_text(encoding="utf-8"))
    assert len(store.data["items"]) == len(saved["items"]) == 5
    assert saved["queue"] == ["m9"]
    assert len(json.loads((tmp_path / "_archive_state.json.bak").read_text(encoding="utf-8"))["items"]) == 5


def test_changes_made_while_the_state_was_unreadable_are_kept(tmp_path, monkeypatch):
    _five_records(tmp_path)
    switch = _break_reads(monkeypatch)
    store = _store(tmp_path)
    store.update_record("new", status="queued")
    store.set_queue(["new"])
    store.save_preset("mine", ["new"])
    switch["broken"] = False
    store.update_settings({"min_free_gb": 77})
    saved = json.loads((tmp_path / "_archive_state.json").read_text(encoding="utf-8"))
    assert saved["queue"] == ["m9", "new"]
    assert len(saved["items"]) == 6
    assert saved["presets"][0]["name"] == "mine"
    assert saved["settings"]["min_free_gb"] == 77


def test_one_failed_read_is_tried_again_at_once(tmp_path, monkeypatch):
    _five_records(tmp_path)
    monkeypatch.setattr(StateStore, "READ_RETRY_SECONDS", (0, 0))
    real = StateStore._read_state
    calls = []

    def flaky(self):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("the share dropped")
        return real(self)

    monkeypatch.setattr(StateStore, "_read_state", flaky)
    store = _store(tmp_path)
    assert store.writable and store.warning is None and len(store.data["items"]) == 5


def test_a_share_that_mounts_late_keeps_its_saved_queue(tmp_path, monkeypatch):
    """The folder was not there at the start, so no file was found. Once it appears it is read, not replaced."""
    share = tmp_path / "share"
    monkeypatch.setattr("app.state.atomic_write_json", lambda *a: (_ for _ in ()).throw(OSError("not mounted")))
    store = StateStore(str(share))
    monkeypatch.undo()
    share.mkdir()
    _five_records(share)
    store.save()
    saved = json.loads((share / "_archive_state.json").read_text(encoding="utf-8"))
    assert len(saved["items"]) == 5 and len(store.data["items"]) == 5


def test_a_queue_with_an_unreadable_state_starts_nothing(tmp_path, monkeypatch, clock, disk):
    from app.main import create_app
    from tests.conftest import make_config

    config = make_config(tmp_path, clock=clock, disk=disk)
    _five_records(tmp_path / "nas")
    _break_reads(monkeypatch)
    app = create_app(config)
    app.state.queue.enqueue(["s01-001"])
    app.state.queue.tick()
    assert app.state.state.data["items"]["s01-001"]["status"] == "queued"
    app.state.queue.shutdown()
    monkeypatch.undo()
    assert len(json.loads((tmp_path / "nas" / "_archive_state.json").read_text(encoding="utf-8"))["items"]) == 5
