"""P1-8: refresh the manifest when the queue finishes, and mirror on a schedule."""

import time

from fastapi.testclient import TestClient

from app.autosync import AutoSync
from app.main import create_app
from app.mirror import MirrorError
from tests.conftest import AUTH, make_config


class FakeMirror:
    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail

    def status(self):
        return {"status": "idle"}

    def start(self, base_dir, target, require_signed=False, **_):
        self.calls.append((target, require_signed))
        if self.fail:
            raise self.fail
        return {"status": "running"}


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


def _sync(app, mirror, clock):
    return AutoSync(app.state.state, lambda: app.state.catalog.all_items(app.state.custom.items()), mirror, app.state.config.data_dir, clock=clock)


def test_queue_drain_with_the_flag_on_writes_the_manifest(app, client, tmp_path):
    client.post("/api/settings", json={"auto_export_manifest": True})
    queue = app.state.queue
    queue._saw_work = True
    queue._drain_announced = False
    queue._after_terminal()
    manifest = tmp_path / "nas" / "ARCHIVE-MANIFEST.json"
    # The export runs on a worker thread that writes the file first and the status after it,
    # so wait for the status, which is the last step.
    deadline = time.time() + 10
    result = ""
    while time.time() < deadline:
        result = client.get("/api/mirror/status").json()["schedule"]["last_export_result"]
        if result:
            break
        time.sleep(0.05)
    assert manifest.exists()
    assert "Manifest refreshed" in result


def test_queue_drain_with_the_flag_off_writes_nothing(app, tmp_path):
    queue = app.state.queue
    queue._saw_work = True
    queue._after_terminal()
    time.sleep(0.2)
    assert not (tmp_path / "nas" / "ARCHIVE-MANIFEST.json").exists()


def test_schedule_waits_while_something_downloads(app, client, tmp_path):
    target = str(tmp_path / "mirror")
    client.post("/api/settings", json={"mirror_interval_hours": 24, "mirror_target": target})
    mirror, clock = FakeMirror(), Clock()
    sync = _sync(app, mirror, clock)
    app.state.state.update_record("s1-001", status="downloading")
    assert sync.tick() is None and mirror.calls == []
    app.state.state.update_record("s1-001", status="completed")
    assert sync.tick() == {"status": "running"}
    assert mirror.calls == [(target, True)]
    assert sync.tick() is None  # not due again until the interval passes
    clock.now += 24 * 3600 + 1
    sync.tick()
    assert len(mirror.calls) == 2


def test_schedule_off_by_default_and_errors_are_recorded(app, client, tmp_path):
    mirror, clock = FakeMirror(MirrorError("A scheduled mirror needs a manifest signed by this computer's key.")), Clock()
    sync = _sync(app, mirror, clock)
    assert sync.tick() is None and mirror.calls == []
    client.post("/api/settings", json={"mirror_interval_hours": 6, "mirror_target": str(tmp_path / "mirror")})
    sync.tick()
    status = sync.status()
    assert "signed" in status["last_error"]
    assert status["next_run"]


def test_scheduled_run_refuses_an_unsigned_manifest_but_mirror_now_allows_it(app, client, tmp_path):
    base = tmp_path / "nas"
    (base / "ARCHIVE-MANIFEST.json").write_text('{"items": []}', encoding="utf-8")
    target = tmp_path / "mirror"
    try:
        app.state.mirror.start(str(base), str(target), background=False, require_signed=True)
    except MirrorError as exc:
        assert "signed" in str(exc)
    else:
        raise AssertionError("unsigned manifest was accepted by the schedule")
    clicked = client.post("/api/mirror", json={"target": str(target)})
    assert clicked.status_code == 200


def test_settings_validate_the_schedule(client):
    assert client.post("/api/settings", json={"mirror_interval_hours": 5000}).status_code == 400
    assert client.post("/api/settings", json={"mirror_target": "relative/folder"}).status_code == 400
    assert client.post("/api/settings", json={"mirror_interval_hours": 0, "mirror_target": ""}).status_code == 200


def test_status_survives_a_restart(tmp_path, clock, disk):
    config = make_config(tmp_path, clock=clock, disk=disk)
    with TestClient(create_app(config), headers=AUTH) as client:
        client.post("/api/settings", json={"mirror_interval_hours": 1, "mirror_target": str(tmp_path / "mirror")})
        client.app.state.autosync.tick()
        first = client.get("/api/mirror/status").json()["schedule"]["last_run"]
    with TestClient(create_app(make_config(tmp_path, clock=clock, disk=disk)), headers=AUTH) as client:
        assert client.get("/api/mirror/status").json()["schedule"]["last_run"] == first
