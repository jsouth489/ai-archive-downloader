import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.drive_builder import DriveError, DriveJob, blocked_reason, redistribution_report
from app.main import create_app
from app.manifest import export_manifest, verify_manifest
from app.routes import drives as drive_routes
from app.signing import sign_archive, verify_signature
from tests.conftest import AUTH, make_config

OPEN, CUSTOM, GATED = "s01-001", "s01-020", "s08-007"


def _archive(tmp_path):
    app = create_app(make_config(tmp_path))
    base = Path(app.state.state.base_dir)
    items = {item["id"]: item for item in app.state.catalog.all_items([])}
    for item_id, files in ((OPEN, {"config.json": b"{}", "model.safetensors": b"x" * 2048}), (CUSTOM, {"w.safetensors": b"k" * 100}), (GATED, {"v.safetensors": b"v" * 10})):
        folder = base / items[item_id]["relpath"]
        folder.mkdir(parents=True, exist_ok=True)
        for name, data in files.items():
            (folder / name).write_bytes(data)
        app.state.state.update_record(item_id, status="completed")
    records = app.state.state.snapshot()["items"]
    export_manifest(str(base), list(items.values()), records)
    sign_archive(str(base), app.state.config.data_dir)
    return app, base, list(items.values()), records


def test_blocked_reasons():
    assert blocked_reason({"license": "Apache 2.0"}) == ""
    assert "Non-commercial" in blocked_reason({"license": "CC-BY-NC-4.0"})
    assert "Custom" in blocked_reason({"license": "Llama community license"})
    assert "not known" in blocked_reason({"license": "Unknown"})
    assert "Gated" in blocked_reason({"license": "Apache 2.0", "gated": True})


def test_redistribution_report(tmp_path):
    app, base, items, records = _archive(tmp_path)
    rows = {row["id"]: row for row in redistribution_report(items, records)}
    assert set(rows) == {OPEN, CUSTOM, GATED}
    assert rows[OPEN]["allowed"] and not rows[CUSTOM]["allowed"] and not rows[GATED]["allowed"]
    manifest = json.loads((base / "ARCHIVE-MANIFEST.json").read_text())
    assert {row["id"] for row in redistribution_report(items, records, manifest)} == {OPEN, CUSTOM, GATED}


def test_build_excludes_restricted_and_signs_drive(tmp_path):
    app, base, items, records = _archive(tmp_path)
    target = tmp_path / "drive"
    job = DriveJob(app.state.config.data_dir)
    status = job.start(str(base), str(target), items, records, background=False)
    assert status["status"] == "done", status
    assert status["included"] == [OPEN]
    assert {row["id"] for row in status["excluded"]} == {CUSTOM, GATED}
    assert status["copied"] == 2 and status["failed"] == 0
    assert (target / "01-llms/Qwen4-35B-A3B/model.safetensors").read_bytes() == b"x" * 2048
    assert not (target / "01-llms/Kimi-K3.1-Pro").exists()
    check = verify_manifest(str(target))
    assert check["ok"] and check["passed"] == 2
    assert verify_signature(str(target), app.state.config.data_dir)["status"] == "valid"
    assert verify_signature(str(target))["status"] == "valid_untrusted"
    readme = (target / "README-FIRST.txt").read_text()
    assert "Apache 2.0" in readme and "LEFT OFF THIS DRIVE" in readme and status["key_id"] in readme
    assert "s01-001" in (target / "LICENSES.csv").read_text()
    # A second build skips files that already match.
    again = job.start(str(base), str(target), items, records, background=False)
    assert again["skipped"] == 2 and again["copied"] == 0


def test_allow_restricted_and_chosen_ids(tmp_path):
    app, base, items, records = _archive(tmp_path)
    job = DriveJob(app.state.config.data_dir)
    status = job.start(str(base), str(tmp_path / "d2"), items, records, item_ids=[CUSTOM], allow_restricted=True, background=False)
    assert status["status"] == "done" and status["included"] == [CUSTOM]
    with pytest.raises(DriveError, match="None of the chosen"):
        job.start(str(base), str(tmp_path / "d3"), items, records, item_ids=[GATED], background=False)


def test_bad_copy_is_not_kept(tmp_path):
    app, base, items, records = _archive(tmp_path)
    (base / "01-llms/Qwen4-35B-A3B/model.safetensors").write_bytes(b"y" * 2048)
    job = DriveJob(app.state.config.data_dir)
    (base / "SHA256SUMS").write_text("tampered\n")
    with pytest.raises(DriveError, match="signature"):
        job.start(str(base), str(tmp_path / "d"), items, records, background=False)
    sign_archive(str(base), app.state.config.data_dir)  # re-signed, but the manifest still lists the old digest
    status = job.start(str(base), str(tmp_path / "d"), items, records, background=False)
    assert status["status"] == "failed" and status["failed"] == 1
    assert not (tmp_path / "d" / "01-llms/Qwen4-35B-A3B/model.safetensors").exists()
    assert not (tmp_path / "d" / "ARCHIVE-MANIFEST.json").exists()


def test_target_safety_and_missing_manifest(tmp_path):
    app, base, items, records = _archive(tmp_path)
    job = DriveJob(app.state.config.data_dir)
    with pytest.raises(DriveError, match="inside the archive"):
        job.start(str(base), str(base / "sub"), items, records, background=False)
    with pytest.raises(DriveError, match="full folder path"):
        job.start(str(base), "relative/drive", items, records, background=False)
    (base / "ARCHIVE-MANIFEST.json").unlink()
    with pytest.raises(DriveError, match="Export the archive manifest"):
        job.start(str(base), str(tmp_path / "x"), items, records, background=False)


def test_drive_routes(tmp_path):
    app, base, items, records = _archive(tmp_path)
    drive_routes.register(app)
    with TestClient(app) as client:
        report = client.get("/api/drives/redistribution", headers=AUTH).json()
        assert report["allowed"] == 1 and report["blocked"] == 2 and report["from_manifest"]
        assert client.post("/api/drives/build", headers=AUTH, json={"target": "rel"}).status_code == 400
        started = client.post("/api/drives/build", headers=AUTH, json={"target": str(tmp_path / "drv")})
        assert started.status_code == 200
        app.state.drives.wait(10)
        assert client.get("/api/drives/build", headers=AUTH).json()["status"] == "done"
        assert client.post("/api/drives/build/cancel", headers=AUTH).status_code == 200
