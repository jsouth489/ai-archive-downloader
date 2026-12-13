"""Feature: aria2 as a download engine for plain URLs."""

import pytest
from fastapi.testclient import TestClient

from app import downloaders
from app.downloaders import DownloadSpec, PythonHttpHandle, RealDownloader, RecordingRunner, aria2_argv, build_spec
from app.installers import install_plan
from app.main import create_app
from app.throttle import RateLimiter
from tests.conftest import AUTH, FakeClock, make_config


def _spec(tmp_path, url="https://example.com/files/model.gguf"):
    return DownloadSpec(item_id="a", method="http", dest=str(tmp_path / "out" / "model.gguf"), is_file=True, label="a", url=url, http_engine="aria2", connections=8)


def test_argv_resumes_splits_and_keeps_the_url_last(tmp_path):
    argv = aria2_argv(_spec(tmp_path), 2 * 1024 * 1024, 8)
    assert argv[0] == "aria2c" and "--continue=true" in argv and "--auto-file-renaming=false" in argv
    assert "--max-connection-per-server=8" in argv and "--split=8" in argv
    assert f"--dir={tmp_path / 'out'}" in argv and "--out=model.gguf.partial" in argv
    assert "--max-overall-download-limit=2048K" in argv
    assert argv[-1] == "https://example.com/files/model.gguf"
    assert "--max-connection-per-server=16" in aria2_argv(_spec(tmp_path), 0, 99)


def test_option_like_urls_are_refused(tmp_path):
    with pytest.raises(ValueError):
        aria2_argv(_spec(tmp_path, url="--on-download-complete=evil"), 0)


def test_engine_runs_aria2_or_falls_back(tmp_path, monkeypatch):
    runner = RecordingRunner()
    monkeypatch.setattr(downloaders, "aria2_binary", lambda: "/usr/bin/aria2c")
    RealDownloader(runner).start(_spec(tmp_path), RateLimiter(FakeClock()), None)
    assert runner.calls[0]["argv"][0] == "/usr/bin/aria2c"
    monkeypatch.setattr(downloaders, "aria2_binary", lambda: None)
    monkeypatch.setattr(downloaders, "download_http", lambda *args: None)
    handle = RealDownloader(RecordingRunner()).start(_spec(tmp_path), RateLimiter(FakeClock()), None)
    assert isinstance(handle, PythonHttpHandle)
    assert any("aria2c is not installed" in line for line in handle.progress.logs)


def test_settings_accept_aria2(tmp_path, clock, disk):
    client = TestClient(create_app(make_config(tmp_path, clock=clock, disk=disk)), headers=AUTH)
    assert client.post("/api/settings", json={"http_engine": "aria2", "aria2_connections": 6}).status_code == 200
    assert client.post("/api/settings", json={"aria2_connections": 40}).status_code == 400
    spec = build_spec({"id": "x", "method": "http", "download_url": "https://e.example/a.zip", "relpath": "a.zip"}, str(tmp_path), {"http_engine": "aria2", "aria2_connections": 6})
    assert spec.http_engine == "aria2" and spec.connections == 6
    assert "aria2" in client.get("/api/snapshot").json()["prereqs"]
    assert install_plan("aria2", {"os": "Darwin", "managers": ["brew"]})["argv"] == ["brew", "install", "aria2"]
