"""The scheduled archive check reports bit rot and never downloads or deletes."""

import hashlib
import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app
from app.manifest import MANIFEST_NAME
from app.scrub import Scrubber
from tests.conftest import AUTH, make_config


class Notes:
    def __init__(self):
        self.events = []

    def dispatch(self, settings, event, detail=None, run_hook=None):
        self.events.append({"event": event, "detail": detail})
        return {}


class FakeState:
    def __init__(self, base, records=None, settings=None):
        self.base_dir = str(base)
        self.records = records or {}
        self._settings = {"scrub_interval_hours": 168, **(settings or {})}
        self.saved = 0

    def snapshot(self):
        return {"items": self.records}

    def settings(self):
        return self._settings

    def update_record(self, item_id, **kw):
        self.records.setdefault(item_id, {}).update(kw)
        return self.records[item_id]

    def save(self):
        self.saved += 1


def _archive(tmp_path, files):
    base = tmp_path / "nas"
    base.mkdir()
    rows = []
    for rel, data in files.items():
        (base / rel).parent.mkdir(parents=True, exist_ok=True)
        (base / rel).write_bytes(data)
        rows.append({"path": rel, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    (base / MANIFEST_NAME).write_text(json.dumps({"items": [{"id": "a", "files": rows}]}))
    return base


def _scrubber(tmp_path, state, items=None, notes=None):
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    return Scrubber(state, lambda: items or [], notes or Notes(), data, clock=lambda: 1000.0)


def test_flipped_byte_is_reported_and_nothing_else_changes(tmp_path):
    base = _archive(tmp_path, {"m/a.bin": b"aaaa", "m/b.bin": b"bbbb"})
    (base / "m/b.bin").write_bytes(b"bbbc")
    state = FakeState(base, {"a": {"status": "completed"}})
    notes = Notes()
    result = _scrubber(tmp_path, state, notes=notes).run_batch(10)
    assert result["mismatches"] == ["m/b.bin"]
    assert state.records["a"]["status"] == "completed"
    assert state.records["a"]["scrub_status"] == "mismatch"
    assert state.records["a"]["checksum_status"] == "scrub_mismatch"
    assert (base / "m/b.bin").exists()
    assert [e["event"] for e in notes.events] == ["scrub_mismatch"]


def test_batches_resume_from_the_cursor(tmp_path):
    base = _archive(tmp_path, {f"m/{n}.bin": bytes([n]) for n in range(5)})
    state = FakeState(base, {"a": {"status": "completed"}})
    scrub = _scrubber(tmp_path, state)
    first = scrub.run_batch(2)
    assert [r["path"] for r in first["rows"]] == ["m/0.bin", "m/1.bin"] and first["in_pass"]
    again = _scrubber(tmp_path, state).run_batch(10)
    assert [r["path"] for r in again["rows"]] == ["m/2.bin", "m/3.bin", "m/4.bin"]
    assert not again["in_pass"]


def test_offline_share_stops_the_batch_and_keeps_the_cursor(tmp_path, monkeypatch):
    base = _archive(tmp_path, {"m/0.bin": b"0", "m/1.bin": b"1", "m/2.bin": b"2"})
    state = FakeState(base, {"a": {"status": "completed"}})
    scrub = _scrubber(tmp_path, state)
    scrub.run_batch(1)
    import app.scrub as mod

    def boom(path, cancel=None):
        raise OSError("network path not found")

    monkeypatch.setattr(mod, "sha256_file", boom)
    result = scrub.run_batch(5)
    assert result["offline"] and result["in_pass"]
    assert state.records["a"]["scrub_status"] == "offline"
    monkeypatch.undo()
    resumed = scrub.run_batch(5)
    assert [r["path"] for r in resumed["rows"]] == ["m/1.bin", "m/2.bin"]


def test_items_without_a_manifest_get_a_baseline_then_compare(tmp_path):
    base = tmp_path / "nas"
    (base / "x").mkdir(parents=True)
    (base / "x/w.bin").write_bytes(b"one")
    state = FakeState(base, {"x": {"status": "completed"}})
    items = [{"id": "x", "relpath": "x", "name": "X"}]
    scrub = _scrubber(tmp_path, state, items)
    assert scrub.run_batch(10)["rows"][0]["result"] == "baseline"
    (base / "x/w.bin").write_bytes(b"two")
    assert scrub.run_batch(10)["rows"][0]["result"] == "mismatch"


def test_interval_zero_does_not_start_and_first_run_waits(tmp_path):
    state = FakeState(tmp_path, settings={"scrub_interval_hours": 0})
    scrub = _scrubber(tmp_path, state)
    scrub.start_background()
    assert scrub._thread is None and not scrub.due(10**9)
    on = _scrubber(tmp_path, FakeState(tmp_path))
    assert not on.due(1000.0) and on.due(1000.0 + 3600)


def test_scrub_skips_while_downloading(tmp_path):
    state = FakeState(tmp_path, {"q": {"status": "downloading"}})
    assert _scrubber(tmp_path, state).tick() is None


def test_routes_never_start_a_download(tmp_path, clock, disk):
    config = make_config(tmp_path, clock=clock, disk=disk)
    app = create_app(config)
    calls = []
    original = app.state.queue.downloader.start
    app.state.queue.downloader.start = lambda *a, **k: calls.append(a) or original(*a, **k)
    base = Path(app.state.state.base_dir)
    (base / "m").mkdir(parents=True, exist_ok=True)
    (base / "m/a.bin").write_bytes(b"good")
    rows = [{"path": "m/a.bin", "size": 4, "sha256": hashlib.sha256(b"gold").hexdigest()}]
    (base / MANIFEST_NAME).write_text(json.dumps({"items": [{"id": "s01-001", "files": rows}]}))
    app.state.state.update_record("s01-001", status="completed")
    with TestClient(app, headers=AUTH) as client:
        assert client.get("/api/scrub/status").json()["enabled"] is True
        result = client.post("/api/scrub/run").json()
        assert result["mismatches"] == ["m/a.bin"]
        assert app.state.state.snapshot()["items"]["s01-001"]["status"] == "completed"
        assert client.post("/api/settings", json={"scrub_interval_hours": 99999}).status_code == 400
    assert calls == []
