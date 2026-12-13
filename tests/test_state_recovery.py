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
