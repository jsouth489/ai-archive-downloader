"""Feature: mirror the archive to a second drive."""

import hashlib
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.mirror import MirrorError, MirrorJob, check_target, safe_relative
from app.signing import sign_archive
from tests.conftest import AUTH, make_config


def _archive(tmp_path, files):
    base = tmp_path / "archive"
    rows = []
    for rel, data in files.items():
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        rows.append({"path": rel, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    base.mkdir(exist_ok=True)
    (base / "ARCHIVE-MANIFEST.json").write_text(json.dumps({"items": [{"id": "x", "files": rows}]}))
    (base / "SHA256SUMS").write_text("".join(f"{row['sha256']}  {row['path']}\n" for row in rows))
    return base, rows


def test_copies_skips_and_never_deletes(tmp_path):
    base, _ = _archive(tmp_path, {"01-llms/m/a.bin": b"aaaa", "02/b.txt": b"bb"})
    mirror = tmp_path / "mirror"
    (mirror / "keep-me.txt").parent.mkdir(parents=True)
    (mirror / "keep-me.txt").write_text("mine")
    job = MirrorJob(tmp_path / "data")
    result = job.start(str(base), str(mirror), background=False)
    status = job.status()
    assert status["status"] == "done" and status["copied"] == 2 and status["failed"] == 0, result
    assert (mirror / "01-llms/m/a.bin").read_bytes() == b"aaaa"
    assert (mirror / "ARCHIVE-MANIFEST.json").is_file() and (mirror / "keep-me.txt").is_file()
    assert not list(mirror.rglob("*.mirror-partial"))
    job.start(str(base), str(mirror), background=False)
    assert job.status()["skipped"] == 2 and job.status()["copied"] == 0


def test_changed_file_is_recopied_and_bad_source_is_not_kept(tmp_path):
    base, _ = _archive(tmp_path, {"a.bin": b"good"})
    mirror = tmp_path / "mirror"
    job = MirrorJob()
    job.start(str(base), str(mirror), background=False)
    (mirror / "a.bin").write_bytes(b"rotx")
    job.start(str(base), str(mirror), background=False)
    assert (mirror / "a.bin").read_bytes() == b"good" and job.status()["copied"] == 1
    (base / "a.bin").write_bytes(b"evil")
    (mirror / "a.bin").unlink()
    job.start(str(base), str(mirror), background=False)
    status = job.status()
    assert status["status"] == "done_with_errors" and not (mirror / "a.bin").exists()


def test_targets_and_paths_are_checked(tmp_path):
    base, _ = _archive(tmp_path, {"a.bin": b"x"})
    with pytest.raises(MirrorError):
        check_target(str(base), str(base / "inside"))
    with pytest.raises(MirrorError):
        check_target(str(base), str(tmp_path))
    with pytest.raises(MirrorError):
        check_target(str(base), "relative/path")
    assert safe_relative("../etc/passwd") is None and safe_relative("/abs") is None and safe_relative("C:/x") is None
    assert str(safe_relative("01/a.bin")) == "01/a.bin"
    manifest = json.loads((base / "ARCHIVE-MANIFEST.json").read_text())
    manifest["items"][0]["files"].append({"path": "../outside.txt", "size": 1, "sha256": ""})
    (base / "ARCHIVE-MANIFEST.json").write_text(json.dumps(manifest))
    (tmp_path / "outside.txt").write_text("secret")
    job = MirrorJob()
    job.start(str(base), str(tmp_path / "mirror"), background=False)
    assert job.status()["failed"] == 1 and (tmp_path / "outside.txt").read_text() == "secret"


def test_tampered_signed_manifest_is_refused(tmp_path):
    base, _ = _archive(tmp_path, {"a.bin": b"x"})
    sign_archive(str(base), tmp_path / "data")
    (base / "SHA256SUMS").write_text("tampered")
    with pytest.raises(MirrorError, match="signature"):
        MirrorJob(tmp_path / "data").start(str(base), str(tmp_path / "mirror"), background=False)


def test_mirror_endpoints(tmp_path, clock, disk):
    client = TestClient(create_app(make_config(tmp_path, clock=clock, disk=disk)), headers=AUTH)
    assert client.post("/api/mirror", json={"target": str(tmp_path / "mirror")}).status_code == 400  # no manifest yet
    client.post("/api/manifest/export")
    started = client.post("/api/mirror", json={"target": str(tmp_path / "mirror")})
    assert started.status_code == 200
    deadline = time.time() + 5
    while client.get("/api/mirror").json()["status"] == "running" and time.time() < deadline:
        time.sleep(0.05)
    final = client.get("/api/mirror").json()
    assert final["status"] == "done" and final["signature"] == "valid"
    assert (tmp_path / "mirror" / "ARCHIVE-MANIFEST.json.sig").is_file()
    assert client.post("/api/mirror", json={"target": str(tmp_path / "nas" / "sub")}).status_code == 400
    assert client.post("/api/mirror/cancel").status_code == 200
