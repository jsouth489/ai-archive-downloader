"""Phase 4: restore drill for the mirror, and restoring files from it."""

import hashlib
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.mirror import MirrorJob
from app.restore import RestoreError, RestoreJob, drill, restore
from app.routes import storage
from app.signing import sign_archive
from tests.conftest import AUTH, make_config


def _archive(base, files):
    rows = []
    for rel, data in files.items():
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        rows.append({"path": rel, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    base.mkdir(parents=True, exist_ok=True)
    (base / "ARCHIVE-MANIFEST.json").write_text(json.dumps({"items": [{"id": "x", "files": rows}]}))
    (base / "SHA256SUMS").write_text("".join(f"{row['sha256']}  {row['path']}\n" for row in rows))
    return rows


def _mirrored(tmp_path):
    data = tmp_path / "data"
    base = tmp_path / "archive"
    _archive(base, {"01/m/a.bin": b"alpha", "02/b.txt": b"beta"})
    sign_archive(str(base), data)
    mirror = tmp_path / "mirror"
    MirrorJob(data).start(str(base), str(mirror), background=False)
    return data, base, mirror


def test_drill_passes_on_a_good_mirror(tmp_path):
    data, base, mirror = _mirrored(tmp_path)
    report = drill(str(base), str(mirror), data)
    assert report["ok"], report
    assert report["passed"] == 2 and report["signature"]["status"] == "valid"
    assert report["verdict"].startswith("Passed")


def test_drill_reports_missing_and_damaged_files(tmp_path):
    data, base, mirror = _mirrored(tmp_path)
    (mirror / "02/b.txt").unlink()
    (mirror / "01/m/a.bin").write_bytes(b"rotted")
    report = drill(str(base), str(mirror), data)
    assert not report["ok"]
    assert [row["path"] for row in report["missing"]] == ["02/b.txt"]
    assert [row["path"] for row in report["mismatch"]] == ["01/m/a.bin"]
    assert "cannot stand in" in report["verdict"]


def test_drill_fails_on_a_tampered_signature_or_stale_manifest(tmp_path):
    data, base, mirror = _mirrored(tmp_path)
    (mirror / "SHA256SUMS").write_text("tampered\n")
    report = drill(str(base), str(mirror), data)
    assert not report["ok"] and report["signature"]["status"] == "invalid"
    data, base, mirror = _mirrored(tmp_path / "second")
    _archive(base, {"01/m/a.bin": b"alpha", "02/b.txt": b"beta", "03/new.bin": b"new"})
    sign_archive(str(base), data)
    report = drill(str(base), str(mirror), data)
    assert not report["ok"] and not report["manifest_current"] and report["missing_count"] == 1


def test_drill_uses_the_mirror_manifest_when_the_archive_lost_it(tmp_path):
    data, base, mirror = _mirrored(tmp_path)
    for name in ("ARCHIVE-MANIFEST.json", "SHA256SUMS"):
        (base / name).unlink()
    report = drill(str(base), str(mirror), data)
    assert report["ok"] and report["manifest_source"] == "mirror"


def test_restore_copies_back_only_missing_or_bad_files(tmp_path):
    data, base, mirror = _mirrored(tmp_path)
    (base / "02/b.txt").unlink()
    (base / "01/m/a.bin").write_bytes(b"broken")
    good_mtime = None
    errors = []
    result = restore(str(base), str(mirror), on_error=lambda rel, message: errors.append(rel))
    assert result["restored"] == 2 and result["failed"] == 0, errors
    assert (base / "02/b.txt").read_bytes() == b"beta" and (base / "01/m/a.bin").read_bytes() == b"alpha"
    good_mtime = (base / "02/b.txt").stat().st_mtime_ns
    again = restore(str(base), str(mirror))
    assert again["restored"] == 0 and again["skipped"] == 2
    assert (base / "02/b.txt").stat().st_mtime_ns == good_mtime
    assert not list(base.rglob("*.restore-partial"))


def test_restore_refuses_a_bad_mirror_copy_and_unsafe_paths(tmp_path):
    data, base, mirror = _mirrored(tmp_path)
    (base / "02/b.txt").unlink()
    (mirror / "02/b.txt").write_bytes(b"evil")
    errors = []
    result = restore(str(base), str(mirror), on_error=lambda rel, message: errors.append(rel))
    assert result["failed"] == 1 and not (base / "02/b.txt").exists() and errors == ["02/b.txt"]
    manifest = json.loads((base / "ARCHIVE-MANIFEST.json").read_text())
    manifest["items"][0]["files"].append({"path": "../escape.txt", "size": 1, "sha256": "0" * 64})
    (base / "ARCHIVE-MANIFEST.json").write_text(json.dumps(manifest))
    errors.clear()
    restore(str(base), str(mirror), on_error=lambda rel, message: errors.append(rel))
    assert "../escape.txt" in errors and not (tmp_path / "escape.txt").exists()


def test_restore_named_paths_only(tmp_path):
    data, base, mirror = _mirrored(tmp_path)
    (base / "02/b.txt").unlink()
    (base / "01/m/a.bin").unlink()
    result = restore(str(base), str(mirror), ["02/b.txt"])
    assert result["restored"] == 1 and (base / "02/b.txt").is_file() and not (base / "01/m/a.bin").exists()


def test_mirror_inside_archive_is_refused(tmp_path):
    data, base, mirror = _mirrored(tmp_path)
    with pytest.raises(RestoreError):
        RestoreJob(data).start_drill(str(base), str(base / "inside"), background=False)


def test_job_reports_drill_failure_status(tmp_path):
    data, base, mirror = _mirrored(tmp_path)
    (mirror / "02/b.txt").unlink()
    job = RestoreJob(data)
    job.start_drill(str(base), str(mirror), background=False)
    status = job.status()
    assert status["status"] == "drill_failed" and not status["report"]["ok"]


def test_routes_drill_and_restore(tmp_path):
    config = make_config(tmp_path)
    app = create_app(config)
    storage.register(app)
    base = tmp_path / "nas"
    _archive(base, {"a.bin": b"one"})
    sign_archive(str(base), config.data_dir)
    mirror = tmp_path / "mirror"
    MirrorJob(config.data_dir).start(str(base), str(mirror), background=False)
    (base / "a.bin").unlink()
    with TestClient(app) as client:
        assert client.post("/api/restore/drill", json={"mirror_dir": str(mirror)}, headers=AUTH).status_code == 200
        status = _wait(client)
        assert status["mode"] == "drill" and status["report"]["ok"], status
        assert client.post("/api/restore/run", json={"mirror_dir": str(mirror)}, headers=AUTH).status_code == 200
        status = _wait(client)
        assert status["report"]["restored"] == 1 and (base / "a.bin").read_bytes() == b"one"
        assert client.post("/api/restore/drill", json={"mirror_dir": "relative"}, headers=AUTH).status_code == 400


def _wait(client):
    for _ in range(200):
        status = client.get("/api/restore", headers=AUTH).json()
        if status["status"] != "running":
            return status
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def _tiny_gguf(path):
    import struct

    def text(value: str) -> bytes:
        raw = value.encode()
        return struct.pack("<Q", len(raw)) + raw

    kv = [
        (text("general.architecture"), 8, text("llama")),
        (text("general.size_label"), 8, text("tiny")),
        (text("llama.block_count"), 4, struct.pack("<I", 1)),
        (text("general.file_type"), 4, struct.pack("<I", 15)),
    ]
    body = b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", len(kv))
    for key, kind, value in kv:
        body += key + struct.pack("<I", kind) + value
    path.write_bytes(body + b"\0" * 64)


def test_drill_says_when_a_mirrored_gguf_was_not_loaded(tmp_path, monkeypatch):
    monkeypatch.setattr("app.gguf_smoke.find_runtime", lambda which=None: None)
    data = tmp_path / "data"
    base = tmp_path / "archive"
    gguf = base / "01" / "model" / "weights.gguf"
    gguf.parent.mkdir(parents=True)
    _tiny_gguf(gguf)
    payload = gguf.read_bytes()
    rows = [{"path": "01/model/weights.gguf", "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}]
    (base / "ARCHIVE-MANIFEST.json").write_text(json.dumps({"items": [{"id": "m", "files": rows, "relpath": "01/model", "status": "completed"}]}))
    (base / "SHA256SUMS").write_text(f"{rows[0]['sha256']}  {rows[0]['path']}\n")
    sign_archive(str(base), data)
    mirror = tmp_path / "mirror"
    MirrorJob(data).start(str(base), str(mirror), background=False)
    report = drill(str(base), str(mirror), data)
    assert report["ok"], report
    assert report["gguf_run"]["ok"] and report["gguf_run"]["checked"] == 1
    assert report["gguf_run"]["state"] == "not tested" and "not loaded" in report["verdict"]


def test_drill_fails_when_the_mirrored_gguf_cannot_load(tmp_path):
    data = tmp_path / "data"
    base = tmp_path / "archive"
    gguf = base / "01" / "model" / "weights.gguf"
    gguf.parent.mkdir(parents=True)
    _tiny_gguf(gguf)
    payload = gguf.read_bytes()
    rows = [{"path": "01/model/weights.gguf", "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}]
    (base / "ARCHIVE-MANIFEST.json").write_text(json.dumps({"items": [{"id": "m", "files": rows}]}))
    (base / "SHA256SUMS").write_text(f"{rows[0]['sha256']}  {rows[0]['path']}\n")
    sign_archive(str(base), data)
    mirror = tmp_path / "mirror"
    MirrorJob(data).start(str(base), str(mirror), background=False)
    (mirror / "01" / "model" / "weights.gguf").write_bytes(b"broken")
    report = drill(str(base), str(mirror), data)
    assert not report["ok"]
    assert not report["gguf_run"]["ok"]


def test_drill_does_not_pass_a_mirror_signed_by_another_key(tmp_path, monkeypatch):
    import app.restore as restore_module

    data, base, mirror = _mirrored(tmp_path)
    monkeypatch.setattr(restore_module, "verify_signature", lambda *_args, **_kw: {"status": "valid_untrusted", "message": "signed by a shipped key"})
    report = drill(str(base), str(mirror), data)
    assert not report["ok"]
