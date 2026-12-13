"""Scheduled catalog update checks: off by default, one alert per new find, never applies."""

from fastapi.testclient import TestClient

from app.main import create_app
from app.notifications import _copy
from app.update_watch import FIRST_RUN_DELAY, UpdateWatch, finding_key
from tests.conftest import AUTH, make_config


class Clock:
    def __init__(self, now=2_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class Settings:
    def __init__(self, **values):
        self.values = {"updates_enabled": False, "updates_interval_hours": 24, **values}

    def settings(self):
        return dict(self.values)


class FakeUpdater:
    def __init__(self, finds=None, fail=False):
        self.finds = list(finds or [])
        self.fail = fail
        self.calls = 0

    def check(self, items):
        self.calls += 1
        if self.fail:
            raise RuntimeError("network down")
        return {"feed_new": [row for row in self.finds if row.get("origin") == "feed"], "upstream_new": [row for row in self.finds if row.get("origin") != "feed"], "error": ""}


class Notes:
    def __init__(self):
        self.sent = []

    def dispatch(self, settings, event, detail=None, run_hook=None):
        self.sent.append((event, detail, run_hook))
        return {}


def _watch(tmp_path, finds=None, clock=None, **settings):
    clock = clock or Clock()
    notes = Notes()
    updater = FakeUpdater(finds)
    watch = UpdateWatch(updater, lambda: [], Settings(**settings), notes, tmp_path, clock=clock)
    return watch, updater, notes, clock


MODEL = {"name": "NewModel-7B", "src": "acme/NewModel-7B", "origin": "huggingface"}
RELEASE = {"name": "llama.cpp b9999", "src": "https://github.com/ggml-org/llama.cpp/releases/tag/b9999", "origin": "github"}


def test_off_by_default_has_no_next_run(tmp_path):
    watch, _, _, _ = _watch(tmp_path)
    assert watch.next_run() is None
    assert not watch.due()
    assert watch.status()["enabled"] is False


def test_first_run_waits_then_follows_the_interval(tmp_path):
    watch, _, _, clock = _watch(tmp_path, updates_enabled=True, updates_interval_hours=6)
    assert not watch.due()
    clock.now += FIRST_RUN_DELAY
    assert watch.due()
    watch.run_once()
    assert not watch.due()
    clock.now += 6 * 3600
    assert watch.due()


def test_interval_is_clamped(tmp_path):
    watch, _, _, _ = _watch(tmp_path, updates_enabled=True, updates_interval_hours=999)
    assert watch.interval_hours() == 168
    watch, _, _, _ = _watch(tmp_path, updates_enabled=True, updates_interval_hours="bad")
    assert watch.interval_hours() == 24


def test_one_notification_per_new_find(tmp_path):
    watch, updater, notes, _ = _watch(tmp_path, finds=[MODEL], updates_enabled=True)
    first = watch.run_once()
    assert first["announced"] == 1 and first["found"] == 1
    assert notes.sent[0][0] == "updates_available"
    assert notes.sent[0][1]["names"] == ["NewModel-7B"]
    assert notes.sent[0][2] is False  # never runs the post-queue hook
    watch.run_once()
    assert len(notes.sent) == 1  # the same find is not announced again
    updater.finds.append(RELEASE)
    third = watch.run_once()
    assert third["announced"] == 1
    assert notes.sent[1][1]["names"] == ["llama.cpp b9999"]


def test_announced_finds_survive_a_restart(tmp_path):
    watch, _, notes, clock = _watch(tmp_path, finds=[MODEL], updates_enabled=True)
    watch.run_once()
    again, _, notes2, _ = _watch(tmp_path, finds=[MODEL], clock=clock, updates_enabled=True)
    again.run_once()
    assert notes2.sent == []
    assert again.status()["last_alert"] == ["NewModel-7B"]


def test_failed_check_is_recorded_not_raised(tmp_path):
    watch, updater, notes, _ = _watch(tmp_path, updates_enabled=True)
    updater.fail = True
    result = watch.run_once()
    assert "network down" in result["error"]
    assert notes.sent == []


def test_finding_key_ignores_case():
    assert finding_key({"origin": "feed", "src": "A/B", "name": "X"}) == finding_key({"origin": "feed", "src": "a/b ", "name": "x"})


def test_copy_for_updates_available():
    _, one = _copy("updates_available", {"names": ["NewModel-7B"], "count": 1})
    assert "NewModel-7B" in one and "Nothing was downloaded" in one
    _, many = _copy("updates_available", {"names": ["a", "b", "c", "d", "e"], "count": 5})
    assert "5 new" in many and "2 more" in many


def test_routes_and_settings_validation(tmp_path):
    finds = [MODEL]
    app = create_app(make_config(tmp_path, updater=None, update_fetch=lambda url: [] if "huggingface" in url else {}))
    app.state.update_watch.updater = FakeUpdater(finds)
    client = TestClient(app)
    status = client.get("/api/update-watch", headers=AUTH).json()
    assert status["enabled"] is False and status["next_run_at"] == ""
    ran = client.post("/api/update-watch/run", headers=AUTH).json()
    assert ran["announced"] == 1
    assert client.post("/api/settings", json={"updates_interval_hours": 0}, headers=AUTH).status_code == 400
    assert client.post("/api/settings", json={"updates_enabled": True, "updates_interval_hours": 12}, headers=AUTH).status_code == 200
    assert client.get("/api/update-watch", headers=AUTH).json()["interval_hours"] == 12
