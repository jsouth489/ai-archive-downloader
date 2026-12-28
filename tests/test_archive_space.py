"""Cached background measurement of the whole archive folder."""

import os
import threading
import time

from fastapi.testclient import TestClient

from app.archive_space import ArchiveSpaceMeter, measure_tree
from app.main import ROOT, create_app
from tests.conftest import AUTH, make_config

JS = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")


def _write(path, data=b"abcd"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_measure_tree_counts_regular_files_and_skips_symlinks(tmp_path):
    archive = tmp_path / "archive"
    _write(archive / "01-llms" / "a.bin", b"1234")
    _write(archive / "02-tools" / "b.bin", b"123456")
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"x" * 50)
    if hasattr(os, "symlink"):
        try:
            os.symlink(outside, archive / "link.bin")
            os.symlink(tmp_path, archive / "escape")
        except OSError:
            pass
    result = measure_tree(str(archive))
    assert result["exists"] is True
    assert result["measured"] is True
    assert result["partial"] is False
    assert result["files"] == 2
    assert result["bytes"] == 10


def test_measure_tree_stops_early_as_partial(tmp_path):
    archive = tmp_path / "archive"
    for index in range(5):
        _write(archive / f"f{index}.bin", b"1234")
    result = measure_tree(str(archive), max_files=2)
    assert result["measured"] is False
    assert result["partial"] is True
    assert result["files"] == 2
    assert result["bytes"] == 8


def test_meter_is_non_blocking_and_reports_scanning(tmp_path):
    archive = tmp_path / "archive"
    _write(archive / "a.bin", b"1234")
    gate = threading.Event()
    started = threading.Event()

    def slow_measure(base_dir, **_kwargs):
        started.set()
        gate.wait(2)
        return measure_tree(base_dir)

    meter = ArchiveSpaceMeter(measure=slow_measure)
    first = meter.status(str(archive))
    assert first["scanning"] is True
    assert first["measured"] is False
    assert started.wait(1)
    gate.set()
    meter.wait(2)
    done = meter.status(str(archive), start=False)
    assert done["scanning"] is False
    assert done["measured"] is True
    assert done["partial"] is False
    assert done["bytes"] == 4
    assert done["files"] == 1
    assert done["cached"] is True


def test_meter_returns_cached_result_until_refresh(tmp_path):
    archive = tmp_path / "archive"
    _write(archive / "a.bin", b"1234")
    calls = {"n": 0}

    def counting_measure(base_dir, **kwargs):
        calls["n"] += 1
        return measure_tree(base_dir, **kwargs)

    meter = ArchiveSpaceMeter(measure=counting_measure)
    meter.status(str(archive))
    meter.wait(2)
    first = meter.status(str(archive), start=False)
    assert first["bytes"] == 4 and first["cached"] is True
    _write(archive / "b.bin", b"123456")
    cached = meter.status(str(archive), start=False)
    assert cached["bytes"] == 4
    assert cached["cached"] is True
    assert calls["n"] == 1
    meter.refresh(str(archive))
    meter.wait(2)
    fresh = meter.status(str(archive), start=False)
    assert fresh["bytes"] == 10
    assert fresh["files"] == 2
    assert fresh["measured"] is True
    assert calls["n"] == 2


def test_meter_refresh_keeps_last_complete_bytes_while_scanning(tmp_path):
    archive = tmp_path / "archive"
    _write(archive / "a.bin", b"1234")
    meter = ArchiveSpaceMeter()
    meter.status(str(archive))
    meter.wait(2)
    assert meter.status(str(archive), start=False)["bytes"] == 4
    gate = threading.Event()

    def slow_measure(base_dir, **_kwargs):
        gate.wait(2)
        _write(archive / "b.bin", b"xx")
        return measure_tree(base_dir)

    meter.measure = slow_measure
    refreshing = meter.refresh(str(archive))
    assert refreshing["scanning"] is True
    assert refreshing["bytes"] == 4
    assert refreshing["cached"] is True
    gate.set()
    meter.wait(2)
    done = meter.status(str(archive), start=False)
    assert done["bytes"] == 6
    assert done["scanning"] is False


def test_meter_partial_progress_is_visible_while_scanning(tmp_path):
    archive = tmp_path / "archive"
    for index in range(4):
        _write(archive / f"f{index}.bin", b"1234")
    seen_partial = threading.Event()
    release = threading.Event()

    def stepping_measure(base_dir, progress=None, **_kwargs):
        if progress:
            progress({"bytes": 4, "files": 1, "measured": False, "partial": True, "exists": True})
        seen_partial.set()
        release.wait(2)
        return measure_tree(base_dir)

    meter = ArchiveSpaceMeter(measure=stepping_measure)
    meter.status(str(archive))
    assert seen_partial.wait(1)
    mid = meter.status(str(archive), start=False)
    assert mid["scanning"] is True
    assert mid["partial"] is True
    assert mid["measured"] is False
    assert mid["bytes"] == 4
    assert mid["files"] == 1
    release.set()
    meter.wait(2)
    done = meter.status(str(archive), start=False)
    assert done["bytes"] == 16
    assert done["partial"] is False
    assert done["measured"] is True


def test_archive_space_routes_and_snapshot(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk))
    archive = tmp_path / "nas"
    _write(archive / "keep.bin", b"abcdef")
    with TestClient(app, headers=AUTH) as client:
        started = client.get("/api/archive-space")
        assert started.status_code == 200
        body = started.json()
        assert "scanning" in body and "bytes" in body
        deadline = time.time() + 3
        while time.time() < deadline:
            body = client.get("/api/archive-space").json()
            if body.get("measured") and not body.get("scanning"):
                break
            time.sleep(0.05)
        expected = measure_tree(str(archive))
        assert body["measured"] is True
        assert body["bytes"] == expected["bytes"]
        assert body["files"] == expected["files"]
        assert body["bytes"] >= 6
        snap = client.get("/api/snapshot").json()
        space = snap["disk"]["archive_space"]
        assert space["bytes"] == expected["bytes"]
        assert space["measured"] is True
        (archive / "more.bin").write_bytes(b"zz")
        cached = client.get("/api/archive-space").json()
        assert cached["bytes"] == expected["bytes"]
        refreshed = client.post("/api/archive-space/refresh")
        assert refreshed.status_code == 200
        grown = measure_tree(str(archive))
        deadline = time.time() + 3
        while time.time() < deadline:
            body = client.get("/api/archive-space").json()
            if body.get("measured") and not body.get("scanning") and body.get("bytes") == grown["bytes"]:
                break
            time.sleep(0.05)
        assert body["bytes"] == grown["bytes"]
        assert grown["bytes"] >= expected["bytes"] + 2


def test_home_storage_shows_measured_archive_space_and_scan_state():
    assert 'data-testid="home-storage"' in HTML
    assert "Archive space used" in JS
    assert "Free on drive" in JS
    assert "still scanning" in JS
    assert "partial" in JS
    assert "archive_space" in JS
