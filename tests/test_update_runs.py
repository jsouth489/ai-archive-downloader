"""Update runs tell the truth: failed lookups, space, retries, and a command that downloads."""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.auto_refresh import AutoRefresh
from app.cli import build_parser, main, update_with_config
from app.disk import MutableDisk
from app.main import ROOT, create_app
from tests.conftest import AUTH, make_config
from tests.test_archive_lock import _other
from tests.test_upstream_diff import ITEM, OLD, TREES, hub

GB = 1_000_000_000
BIG = {rev: [{**row, "size": 30 * GB, "lfs": {**row["lfs"], "size": 30 * GB}} if row.get("lfs") else row for row in rows] for rev, rows in TREES.items()}


def _offline(url, token=None):
    raise OSError("network is unreachable")


def _app(tmp_path, fetch, **kwargs):
    config = make_config(tmp_path, **kwargs)
    config.checksum_fetch = fetch
    app = create_app(config)
    _archive_small_model(app, tmp_path)
    return app


def _archive_small_model(app, tmp_path):
    app.state.custom.add_item(dict(ITEM))
    folder = tmp_path / "nas" / "01-llms" / "small"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.json").write_text("{}", encoding="utf-8")
    app.state.state.update_record(ITEM["id"], status="completed", resolved_revision=OLD)
    app.state.state.save()


# ----- Failed lookups -------------------------------------------------------


def test_a_failed_lookup_is_never_reported_as_up_to_date(tmp_path):
    app = _app(tmp_path, _offline)
    result = app.state.repo_refresh.run_now()
    assert result["status"] == "done_with_errors"
    assert result["failed"] == 1 and result["unchanged"] == 0 and result["compared"] == 0
    assert result["errors"][0]["path"] == ITEM["id"]
    assert "matches upstream" not in result["message"] and "Could not check" in result["message"]
    assert app.state.repo_refresh.last()["status"] == "done_with_errors"


def test_one_failure_among_good_lookups_is_counted_beside_them(tmp_path):
    good = hub(TREES)
    app = _app(tmp_path, lambda url, token=None: _offline(url) if "other" in url else good(url, token))
    app.state.custom.add_item({**ITEM, "id": "custom-other", "src": "acme/other", "relpath": "01-llms/other"})
    app.state.state.update_record("custom-other", status="completed", resolved_revision=OLD)
    result = app.state.repo_refresh.run_now(download=False)
    assert (result["compared"], result["failed"], result["updated"]) == (1, 1, 1)
    assert result["message"] == "Checked 1 archived repo(s). Could not check 1, so newer files there may be missing. 1 have a newer revision."


def test_items_with_nothing_to_compare_or_a_pin_are_not_failures(tmp_path):
    app = _app(tmp_path, _offline)
    app.state.state.update_record(ITEM["id"], pinned_revision=OLD)
    app.state.custom.add_item({**ITEM, "id": "custom-web", "kind": "web", "method": "http", "src": "https://example.com/a.bin", "download_url": "https://example.com/a.bin", "relpath": "01-llms/a.bin"})
    app.state.state.update_record("custom-web", status="completed")
    result = app.state.repo_refresh.run_now()
    assert result["failed"] == 0 and result["status"] == "done" and len(result["skipped"]) == 2
    assert app.state.repo_refresh.last()["status"] == "done"


# ----- Space ----------------------------------------------------------------


def test_an_update_that_does_not_fit_is_held_until_the_user_says_so(tmp_path):
    app = _app(tmp_path, hub(BIG), disk=MutableDisk(25 * GB), settings={"min_free_gb": 1})
    client = TestClient(app, headers=AUTH)
    assert client.post("/api/refresh", json={"download": True}).status_code == 200
    app.state.repo_refresh.wait(10)
    held = client.get("/api/refresh").json()["refresh"]
    assert held["held_for_space"] == [ITEM["id"]] and held["queued"] == []
    assert "Held 1 back because free space is short." in held["message"]
    assert app.state.state.queue() == [] and app.state.state.record(ITEM["id"])["status"] == "completed"
    client.post("/api/refresh", json={"download": True, "confirm_space": True})
    app.state.repo_refresh.wait(10)
    assert client.get("/api/refresh").json()["refresh"]["queued"] == [ITEM["id"]]


def test_two_updates_that_only_fit_one_at_a_time_do_not_both_queue(tmp_path):
    fetch = hub(BIG)
    app = _app(tmp_path, lambda url, token=None: fetch(url.replace("acme/second", "acme/small"), token), disk=MutableDisk(45 * GB), settings={"min_free_gb": 1})
    app.state.custom.add_item({**ITEM, "id": "custom-second", "src": "acme/second", "relpath": "01-llms/second"})
    app.state.state.update_record("custom-second", status="completed", resolved_revision=OLD)
    result = app.state.repo_refresh.run_now()
    assert len(result["queued"]) == 1 and len(result["held_for_space"]) == 1


def test_the_page_offers_queue_anyway_only_for_held_updates():
    js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="refresh-anyway"' in html
    assert 'addEventListener("click", () => startRefresh(false))' in js
    assert 'addEventListener("click", () => startRefresh(true))' in js
    assert "job.held_for_space" in js


# ----- The daily run --------------------------------------------------------


class _Refresh:
    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def running(self):
        return False

    def run_now(self, download=True, confirm_space=True):
        self.calls.append({"download": download, "confirm_space": confirm_space})
        result = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(result, Exception):
            raise result
        return result


FAILED = {"status": "done_with_errors", "failed": 3, "compared": 0, "message": "Could not check any of the 3 archived repo(s)."}
PARTLY = {"status": "done_with_errors", "failed": 1, "compared": 2, "message": "Checked 2 archived repo(s). Could not check 1."}
GOOD = {"status": "done", "failed": 0, "compared": 3, "message": "Checked 3 archived repo(s)."}


def _daily(tmp_path, refresh):
    clock = {"now": datetime(2026, 12, 24, 3, 0, 0)}
    settings = SimpleNamespace(settings=lambda: {"auto_refresh_enabled": True, "auto_refresh_time": "03:00"})
    job = AutoRefresh(refresh, settings, tmp_path, clock=lambda: clock["now"].timestamp(), now_local=lambda: clock["now"])
    return job, clock


def _poll(job, clock, hours):
    for _ in range(int(hours * 120)):
        job.tick()
        clock["now"] += timedelta(seconds=30)


def test_an_offline_night_is_retried_with_growing_waits(tmp_path):
    refresh = _Refresh(FAILED)
    job, clock = _daily(tmp_path, refresh)
    _poll(job, clock, 1)
    assert len(refresh.calls) == 4, "at 0, 5, 15 and 35 minutes"
    _poll(job, clock, 22)
    assert len(refresh.calls) <= 12
    status = job.status()
    assert status["last_success_at"] == "" and "Could not check" in status["last_error"] and status["retry_at"]
    refresh.results = [GOOD]
    _poll(job, clock, 4.5)
    assert job.status()["last_success_at"] and job.status()["retry_at"] == ""


def test_the_wait_survives_a_restart(tmp_path):
    refresh = _Refresh(RuntimeError("no archive"))
    job, clock = _daily(tmp_path, refresh)
    job.tick()
    again = AutoRefresh(refresh, job.state, tmp_path, clock=job.clock, now_local=job.now_local)
    clock["now"] += timedelta(minutes=1)
    assert not again.due()
    clock["now"] += timedelta(minutes=5)
    assert again.due()


def test_a_run_the_user_stops_is_done_for_the_day(tmp_path):
    refresh = _Refresh({"status": "cancelled"})
    job, clock = _daily(tmp_path, refresh)
    _poll(job, clock, 23)
    assert len(refresh.calls) == 1
    assert job.status()["last_success_at"] == ""
    _poll(job, clock, 2)
    assert len(refresh.calls) == 2, "the next day runs as usual"


def test_a_partly_failed_run_is_done_for_the_day_and_says_so(tmp_path):
    refresh = _Refresh(PARTLY)
    job, clock = _daily(tmp_path, refresh)
    _poll(job, clock, 3)
    assert len(refresh.calls) == 1
    assert "Could not check 1" in job.status()["last_error"]


def test_the_daily_run_never_overrides_the_space_check(tmp_path):
    refresh = _Refresh(GOOD)
    job, _clock = _daily(tmp_path, refresh)
    job.tick()
    assert refresh.calls == [{"download": True, "confirm_space": False}]


# ----- offline-ai-archive update --------------------------------------------


def _update(tmp_path, fetch, *flags, **kwargs):
    seed = _app(tmp_path, fetch, **kwargs)
    seed.state.queue.shutdown()
    seed.state.state.release_lock()
    config = make_config(tmp_path, fake_polls=1, **kwargs)
    config.checksum_fetch = fetch
    args = build_parser().parse_args(["update", *flags])
    return update_with_config(config, args, sleep=lambda _s: None)


def _saved(tmp_path):
    return json.loads((tmp_path / "nas" / "_archive_state.json").read_text(encoding="utf-8"))


def test_the_update_command_downloads_before_it_exits(tmp_path, capsys):
    code = _update(tmp_path, hub(TREES), settings={"auto_verify_checksums": False})
    out = capsys.readouterr().out
    assert code == 0, out
    assert "Downloaded 1 item(s)." in out
    saved = _saved(tmp_path)
    assert saved["queue"] == [] and saved["items"][ITEM["id"]]["status"] == "completed"
    assert saved["items"][ITEM["id"]]["resolved_revision"] != OLD


def test_check_only_downloads_nothing(tmp_path, capsys):
    assert _update(tmp_path, hub(TREES), "--check-only") == 0
    assert "1 have a newer revision" in capsys.readouterr().out
    assert _saved(tmp_path)["items"][ITEM["id"]]["resolved_revision"] == OLD


def test_the_update_command_fails_when_nothing_could_be_checked(tmp_path, capsys):
    assert _update(tmp_path, _offline) == 1
    assert "Could not check custom-hf" in capsys.readouterr().err


def test_the_update_command_says_what_did_not_fit(tmp_path, capsys):
    assert _update(tmp_path, hub(BIG), disk=MutableDisk(25 * GB), settings={"min_free_gb": 1}) == 3
    assert "Held back for space: custom-hf" in capsys.readouterr().err


def test_the_update_command_needs_the_folder_and_the_lock(tmp_path, capsys, monkeypatch):
    for key in ("AI_ARCHIVE_DATA_DIR", "AI_ARCHIVE_NO_DEFAULT_APP", "AI_ARCHIVE_AUTOSTART", "AI_ARCHIVE_BASE"):
        monkeypatch.setenv(key, "")
    assert main(["--data-dir", str(tmp_path / "data"), "update", "--archive", str(tmp_path / "not-there")]) == 2
    assert "not reachable" in capsys.readouterr().err
    (tmp_path / "nas").mkdir()
    _other(tmp_path / "nas")
    config = make_config(tmp_path)
    assert update_with_config(config, build_parser().parse_args(["update"])) == 4
    assert "other-pc" in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["--ignore-space", "--max-hours=2"])
def test_update_flags_parse(flag):
    build_parser().parse_args(["update", flag])
