"""Phase 4: hard-link identical files inside the archive."""

import errno
import hashlib
import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from app import dedupe
from app.dedupe import DedupeJob, apply, scan
from app.main import create_app
from app.routes import storage
from tests.conftest import AUTH, make_config

BIG = b"x" * 2048


def _write(base, rel, data):
    path = base / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _archive(tmp_path):
    base = tmp_path / "archive"
    _write(base, "01/a/model.bin", BIG)
    _write(base, "01/b/model.bin", BIG)
    _write(base, "02/c/copy.bin", BIG)
    _write(base, "02/d/other.bin", b"y" * 2048)
    _write(base, "02/e/small.txt", b"x" * 10)
    _write(base, "02/e/small2.txt", b"x" * 10)
    _write(base, "03/.git/objects/pack.bin", BIG)
    return base


def test_scan_groups_identical_files_and_changes_nothing(tmp_path):
    base = _archive(tmp_path)
    before = {path: path.stat().st_ino for path in base.rglob("*") if path.is_file()}
    result = scan(str(base), min_size=1024)
    assert result["group_count"] == 1
    group = result["groups"][0]
    assert sorted(group["paths"]) == ["01/a/model.bin", "01/b/model.bin", "02/c/copy.bin"]
    assert group["sha256"] == hashlib.sha256(BIG).hexdigest()
    assert result["bytes_saved_possible"] == 2 * len(BIG)
    assert all(path.stat().st_ino == inode for path, inode in before.items())


def test_default_minimum_skips_small_files(tmp_path):
    base = _archive(tmp_path)
    assert scan(str(base))["group_count"] == 0


def test_manifest_digests_are_reused(tmp_path):
    base = _archive(tmp_path)
    rows = [{"path": rel, "size": len(BIG), "sha256": hashlib.sha256(BIG).hexdigest()} for rel in ("01/a/model.bin", "01/b/model.bin")]
    time.sleep(0.01)
    (base / "ARCHIVE-MANIFEST.json").write_text(json.dumps({"items": [{"id": "x", "files": rows}]}))
    result = scan(str(base), min_size=1024)
    assert result["digests_reused"] == 2 and result["files_hashed"] == 2


@pytest.mark.skipif(os.name == "nt", reason="inode check is POSIX only")
def test_apply_links_duplicates_and_rescan_finds_nothing(tmp_path):
    base = _archive(tmp_path)
    result = scan(str(base), min_size=1024)
    done = apply(str(base), result["groups"])
    assert done["linked"] == 2 and done["bytes_saved"] == 2 * len(BIG) and done["link_errors"] == 0
    inodes = {(base / rel).stat().st_ino for rel in ("01/a/model.bin", "01/b/model.bin", "02/c/copy.bin")}
    assert len(inodes) == 1
    assert (base / "02/c/copy.bin").read_bytes() == BIG
    assert not list(base.rglob("*.dedupe-partial"))
    assert scan(str(base), min_size=1024)["group_count"] == 0
    again = apply(str(base), result["groups"])
    assert again["linked"] == 0 and again["skipped"] == 2


def test_changed_file_is_left_alone(tmp_path):
    base = _archive(tmp_path)
    groups = scan(str(base), min_size=1024)["groups"]
    (base / "02/c/copy.bin").write_bytes(b"z" * 2048)
    errors = []
    done = apply(str(base), groups, on_error=lambda rel, message: errors.append(rel))
    assert (base / "02/c/copy.bin").read_bytes() == b"z" * 2048
    assert done["linked"] == 1 and errors == ["02/c/copy.bin"]


def test_refused_links_are_reported_not_fatal(tmp_path, monkeypatch):
    base = _archive(tmp_path)
    groups = scan(str(base), min_size=1024)["groups"]

    def refuse(src, dst):
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(dedupe.os, "link", refuse)
    done = apply(str(base), groups)
    assert done["linked"] == 0 and done["link_errors"] == 0 and len(done["refused"]) == 1
    assert all((base / rel).read_bytes() == BIG for rel in groups[0]["paths"])
    assert not list(base.rglob("*.dedupe-partial"))


def test_paths_outside_the_archive_are_skipped(tmp_path):
    base = _archive(tmp_path)
    outside = _write(tmp_path, "outside.bin", BIG)
    group = {"sha256": hashlib.sha256(BIG).hexdigest(), "size": len(BIG), "paths": ["01/a/model.bin", "../outside.bin"]}
    errors = []
    done = apply(str(base), [group], on_error=lambda rel, message: errors.append(rel))
    assert done["linked"] == 0 and errors == ["../outside.bin"]
    assert outside.stat().st_nlink == 1


def test_job_needs_scan_before_apply(tmp_path):
    job = DedupeJob()
    with pytest.raises(ValueError):
        job.start_apply(str(tmp_path))


def _wait(client, path):
    for _ in range(200):
        status = client.get(path, headers=AUTH).json()
        if status["status"] != "running":
            return status
        time.sleep(0.02)
    raise AssertionError("job did not finish")


@pytest.mark.skipif(os.name == "nt", reason="inode check is POSIX only")
def test_routes_scan_then_apply(tmp_path):
    config = make_config(tmp_path)
    app = create_app(config)
    storage.register(app)
    base = tmp_path / "nas"
    for rel in ("a/x.bin", "b/x.bin"):
        _write(base, rel, b"q" * (2 * 1024 * 1024))
    with TestClient(app) as client:
        assert client.post("/api/dedupe/scan", json={}, headers=AUTH).status_code == 200
        status = _wait(client, "/api/dedupe")
        assert status["mode"] == "scan" and status["result"]["group_count"] == 1
        assert status["result"]["bytes_saved_possible"] == 2 * 1024 * 1024
        assert client.post("/api/dedupe/apply", json={}, headers=AUTH).status_code == 200
        status = _wait(client, "/api/dedupe")
        assert status["status"] == "done" and status["result"]["linked"] == 1
        assert (base / "a/x.bin").stat().st_ino == (base / "b/x.bin").stat().st_ino
        assert client.post("/api/dedupe/apply", json={}, headers=AUTH).status_code == 400
