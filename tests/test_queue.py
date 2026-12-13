from fastapi.testclient import TestClient

from app.downloaders import FakeDownloader
from app.main import create_app
from tests.conftest import AUTH, make_config


def _item(app, src=None, name=None):
    for item in app.state.catalog.items.values():
        if src and item["src"] == src and (name is None or item["name"] == name):
            return item
        if name and item["name"] == name:
            return item
    raise KeyError(src or name)


def test_queue_pause_resume_cancel_reorder_and_on_nas(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, fake_polls=8, settings={"max_concurrent": 1}))
    queue = app.state.queue
    first = _item(app, name="AnyJev (serving code)")
    second = _item(app, name="CLM (serving code)")
    third = _item(app, name="jevos (CPU decider)")
    result = queue.enqueue([first["id"], second["id"], third["id"]])
    assert result["queued"] == [first["id"], second["id"], third["id"]]
    assert any("GGUF trap" in warning for warning in result["warnings"])
    queue.reorder(third["id"], "top")
    assert queue.state.queue()[0] == third["id"]
    queue.tick()
    assert queue.state.record(third["id"])["status"] == "downloading"
    assert queue.state.record(first["id"])["status"] == "queued"
    queue.pause(third["id"])
    assert queue.state.record(third["id"])["status"] == "paused"
    queue.resume(third["id"])
    queue.tick()
    assert queue.state.record(third["id"])["status"] == "downloading"
    queue.cancel(third["id"])
    assert queue.state.record(third["id"])["status"] == "cancelled"
    queue.pause_all()
    assert queue.state.record(first["id"])["status"] == "paused"
    queue.resume_all()
    assert queue.state.record(first["id"])["status"] == "queued"
    queue.mark_on_nas(second["id"], True)
    assert queue.state.record(second["id"])["status"] == "on_nas"
    assert second["id"] not in queue.state.queue()
    untouched = _item(app, src="Qwen/Qwen4-35B-A3B")
    assert queue.state.record(untouched["id"])["status"] == "not_started"


def test_retry_backoff_and_permanent_failure(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, settings={"max_retries": 3, "retry_base_seconds": 2}))
    item = _item(app, name="AnyJev (serving code)")
    app.state.queue.downloader = FakeDownloader(scripts={item["id"]: ["transient", "ok"]}, polls=1)
    queue = app.state.queue
    queue.enqueue([item["id"]])
    queue.tick()
    queue.tick()
    assert queue.state.record(item["id"])["status"] == "failed"
    assert queue.state.record(item["id"])["auto_retry"] is True
    queue.tick()
    assert queue.state.record(item["id"])["status"] == "failed"
    clock.advance(seconds=2)
    queue.tick()
    assert queue.state.record(item["id"])["status"] == "downloading"
    queue.tick()
    assert queue.state.record(item["id"])["status"] == "completed"

    other = _item(app, name="CLM (serving code)")
    queue.downloader = FakeDownloader(scripts={other["id"]: ["permanent"]}, polls=1)
    queue.enqueue([other["id"]])
    queue.tick()
    queue.tick()
    assert queue.state.record(other["id"])["status"] == "failed"
    clock.advance(seconds=500)
    queue.tick()
    assert queue.state.record(other["id"])["status"] == "failed"


def test_max_attempts_stops_backoff(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, settings={"max_retries": 2, "retry_base_seconds": 1}))
    item = _item(app, name="AnyJev (serving code)")
    app.state.queue.downloader = FakeDownloader(scripts={item["id"]: ["transient", "transient", "ok"]}, polls=1)
    queue = app.state.queue
    queue.enqueue([item["id"]])
    queue.tick()
    queue.tick()
    assert queue.state.record(item["id"])["attempts"] == 1
    clock.advance(seconds=1)
    queue.tick()
    queue.tick()
    assert queue.state.record(item["id"])["status"] == "failed"
    assert queue.state.record(item["id"])["auto_retry"] is False
    clock.advance(seconds=100)
    queue.tick()
    assert queue.state.record(item["id"])["status"] == "failed"


def test_schedule_window_and_override(tmp_path, disk):
    from tests.conftest import FakeClock

    clock = FakeClock(hour=15)
    app = create_app(
        make_config(
            tmp_path,
            clock=clock,
            disk=disk,
            settings={"schedule_enabled": True, "schedule_start_hour": 22, "schedule_end_hour": 7, "max_concurrent": 1},
        )
    )
    item = _item(app, name="AnyJev (serving code)")
    queue = app.state.queue
    queue.enqueue([item["id"]])
    queue.tick()
    assert queue.state.record(item["id"])["status"] == "queued"
    queue.update_settings({"schedule_override": True})
    queue.tick()
    assert queue.state.record(item["id"])["status"] == "downloading"
    queue.update_settings({"schedule_override": False})
    queue.tick()
    assert queue.state.record(item["id"])["status"] == "paused"
    clock.advance(hours=8)
    assert clock.now().hour == 23
    queue.tick()
    assert queue.state.record(item["id"])["status"] == "downloading"


def test_disk_threshold_pauses_and_preflight_blocks(tmp_path, clock):
    from app.disk import MutableDisk

    probe = MutableDisk(10**18)
    app = create_app(make_config(tmp_path, clock=clock, disk=probe, fake_polls=30, settings={"min_free_gb": 20, "max_concurrent": 1}))
    queue = app.state.queue
    small = _item(app, name="AnyJev (serving code)")
    queue.enqueue([small["id"]])
    queue.tick()
    assert queue.state.record(small["id"])["status"] == "downloading"
    probe.free = 0
    queue.tick()
    assert queue.disk_hold is True
    assert queue.state.record(small["id"])["status"] == "paused"
    probe.free = 10**18
    queue.tick()
    assert queue.state.record(small["id"])["status"] == "downloading"
    giant = _item(app, name="Kimi K3.1 Pro")
    probe.free = 1000
    try:
        queue.enqueue([giant["id"]])
        raised = False
    except Exception as exc:
        raised = True
        assert exc.preflight["ok"] is False
        assert "Free space is lower" in exc.preflight["message"]
    assert raised
    result = queue.enqueue([giant["id"]], confirm_space=True)
    assert giant["id"] in result["queued"]


def test_throttle_limits_bytes_per_tick(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, fake_polls=6, settings={"throttle_enabled": True, "throttle_mbps": 1, "max_concurrent": 1}))
    item = _item(app, name="AnyJev (serving code)")
    queue = app.state.queue
    queue.enqueue([item["id"]])
    queue.tick()
    queue.tick()
    done = queue.state.record(item["id"])["bytes_done"]
    assert 0 < done <= 1_000_000
    queue.tick()
    assert queue.state.record(item["id"])["bytes_done"] == done
    clock.advance(seconds=2)
    queue.tick()
    assert queue.state.record(item["id"])["bytes_done"] > done


def test_companion_warning_for_split_image_files(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk))
    model = _item(app, name="FLUX.2 klein 4B diffusion model")
    result = app.state.queue.enqueue([model["id"]])
    assert any("Companion files" in warning for warning in result["warnings"])
    encoder = _item(app, name="FLUX.2 klein 4B text encoder (qwen_3_4b)")
    vae = _item(app, name="FLUX.2 klein 4B VAE")
    full = app.state.queue.enqueue([encoder["id"], vae["id"]])
    assert not any("Companion files" in warning for warning in full["warnings"])


def test_weekday_window_rules():
    from app.schedule import window_is_open, window_message

    # 2026-12-15 is a Tuesday (weekday 1).
    assert window_is_open(23, 22, 7, True, False, 1, [1])
    assert window_is_open(3, 22, 7, True, False, 2, [1])  # early Wednesday belongs to Tuesday's window
    assert not window_is_open(23, 22, 7, True, False, 2, [1])
    assert not window_is_open(12, 22, 7, True, False, 2, [1])
    assert not window_is_open(3, 22, 7, True, False, 1, [1])  # early Tuesday belongs to Monday
    assert window_is_open(9, 8, 17, True, False, 1, [1]) and not window_is_open(9, 8, 17, True, False, 2, [1])
    for days in (None, [], [0, 1, 2, 3, 4, 5, 6]):
        assert window_is_open(23, 22, 7, True, False, 2, days)
    assert window_is_open(12, 22, 7, True, True, 2, [1])  # override still wins
    assert "Tue" in window_message(12, 22, 7, True, False, 2, [1])
    assert "Tue" not in window_message(12, 22, 7, True, False, 2, None)


def test_schedule_days_setting_is_validated_and_defaults_to_every_day(tmp_path):
    from app.config import DEFAULT_SETTINGS

    assert DEFAULT_SETTINGS["schedule_days"] == [0, 1, 2, 3, 4, 5, 6]
    app = create_app(make_config(tmp_path))
    with TestClient(app, headers=AUTH) as client:
        assert client.post("/api/settings", json={"schedule_days": [7]}).status_code == 400
        assert client.post("/api/settings", json={"schedule_days": [True]}).status_code in {400, 422}
        ok = client.post("/api/settings", json={"schedule_days": [3, 1, 1]})
        assert ok.status_code == 200, ok.text
        assert app.state.state.settings()["schedule_days"] == [1, 3]
