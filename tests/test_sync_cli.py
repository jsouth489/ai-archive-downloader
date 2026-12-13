"""Feature: `python -m app sync` drains the queue without a browser, then exits."""

import pytest

from app.cli import build_parser, main
from app.main import create_app
from app.sync import SCHTASKS_EXAMPLE, run_sync
from tests.conftest import make_config

ITEM_ID = "s02-012"


@pytest.fixture
def clean_env(monkeypatch):
    for key in ("AI_ARCHIVE_DATA_DIR", "AI_ARCHIVE_NO_DEFAULT_APP", "AI_ARCHIVE_AUTOSTART", "AI_ARCHIVE_BASE"):
        monkeypatch.setenv(key, "")
    return monkeypatch


def test_sync_exits_zero_when_the_queue_drains(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, fake_polls=1, settings={"auto_verify_checksums": False}))
    app.state.queue.enqueue([ITEM_ID], confirm_space=True)
    code, report = run_sync(app, sleep=lambda _s: None, poll=0)
    assert code == 0 and report["completed"] == [ITEM_ID] and report["failed"] == [] and not report["stopped"]
    assert app.state.state.record(ITEM_ID)["status"] == "completed"


def test_no_download_reports_status_only(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, fake_polls=1))
    app.state.queue.enqueue([ITEM_ID], confirm_space=True)
    calls = []
    app.state.queue.downloader.start = lambda *args: calls.append(args)
    code, report = run_sync(app, no_download=True, sleep=lambda _s: None)
    assert code == 0 and calls == [] and report["mode"] == "status" and report["queue"]["queued"] == 1


def test_a_closed_window_stops_with_code_three(tmp_path, clock, disk):
    settings = {"schedule_enabled": True, "schedule_start_hour": (clock.now().hour + 2) % 24, "schedule_end_hour": (clock.now().hour + 3) % 24}
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, fake_polls=1, settings=settings))
    app.state.queue.enqueue([ITEM_ID], confirm_space=True)
    code, report = run_sync(app, sleep=lambda _s: None, poll=0)
    assert code == 3 and "window is closed" in report["stopped"]


def test_a_missing_archive_exits_non_zero(tmp_path, clean_env, capsys):
    data = tmp_path / "data"
    code = main(["--data-dir", str(data), "sync", "--archive", str(tmp_path / "not-there")])
    assert code == 2 and "not reachable" in capsys.readouterr().err


def test_help_prints_a_task_example_and_registers_nothing():
    parser = build_parser()
    sync = parser._subparsers._group_actions[0].choices["sync"]
    assert SCHTASKS_EXAMPLE in sync.format_help()
    assert "/RU" not in SCHTASKS_EXAMPLE and "-m app sync" in SCHTASKS_EXAMPLE
