"""Wheel captures are pinned to the restore target and locked by sha256."""

import hashlib
import json

from fastapi.testclient import TestClient

from app.downloaders import DownloadSpec, ProcDownloadHandle, RecordingRunner, build_spec, pip_argv
from app.main import create_app
from app.wheels import LOCK_NAME, check_lock, parse_wheel, write_lock
from tests.conftest import AUTH, make_config

WHEEL = "torch-2.5.1-cp312-cp312-win_amd64.whl"


def _spec(dest, **kw):
    return DownloadSpec(item_id="w", method="pip", dest=str(dest), is_file=False, label="w", packages=["torch", "numpy"], **kw)


def test_argv_targets_the_restore_machine(tmp_path):
    argv = pip_argv(_spec(tmp_path))
    joined = " ".join(argv)
    assert "--platform win_amd64" in joined
    assert "--python-version 3.12" in joined
    assert "--only-binary=:all:" in argv
    assert "--implementation cp" in joined
    assert argv[-2:] == ["-d", str(tmp_path)]


def test_settings_choose_the_target(tmp_path):
    item = {"id": "s10-008", "method": "pip", "packages": ["torch"], "relpath": "10-glue/wheels"}
    spec = build_spec(item, str(tmp_path), {"wheel_python": "3.11", "wheel_platform": "manylinux2014_x86_64"})
    joined = " ".join(pip_argv(spec))
    assert "--python-version 3.11" in joined and "--platform manylinux2014_x86_64" in joined


def test_unknown_target_falls_back_to_the_default(tmp_path):
    joined = " ".join(pip_argv(_spec(tmp_path, wheel_python="2.7", wheel_platform="anything")))
    assert "--python-version 3.12" in joined and "--platform win_amd64" in joined


def test_wheel_name_is_parsed_and_hashed(tmp_path):
    assert parse_wheel(WHEEL)["platform_tag"] == "win_amd64"
    assert parse_wheel("not-a-wheel.tar.gz") is None
    (tmp_path / WHEEL).write_bytes(b"wheel bytes")
    lock = write_lock(tmp_path, "3.12", "win_amd64")
    row = lock["wheels"][0]
    assert row["filename"] == WHEEL and row["name"] == "torch" and row["version"] == "2.5.1"
    assert row["sha256"] == hashlib.sha256(b"wheel bytes").hexdigest()
    stored = json.loads((tmp_path / LOCK_NAME).read_text())
    assert stored["platform"] == "win_amd64"
    assert not list(tmp_path.glob("*.tmp"))


def test_check_lock_finds_changes(tmp_path):
    (tmp_path / WHEEL).write_bytes(b"wheel bytes")
    write_lock(tmp_path, "3.12", "win_amd64")
    assert check_lock(tmp_path)["ok"]
    (tmp_path / WHEEL).write_bytes(b"changed")
    (tmp_path / "extra-1.0-py3-none-any.whl").write_bytes(b"x")
    result = check_lock(tmp_path)
    assert not result["ok"] and result["changed"] == [WHEEL] and result["extra"] == ["extra-1.0-py3-none-any.whl"]


def test_finished_pip_download_writes_the_lock(tmp_path):
    (tmp_path / WHEEL).write_bytes(b"wheel bytes")
    proc = RecordingRunner().start(["pip"], {})
    progress = ProcDownloadHandle(_spec(tmp_path), proc, None).poll()
    assert progress.finished
    assert progress.record["wheel_lock_count"] == 1
    assert (tmp_path / LOCK_NAME).exists()


def test_relock_and_settings(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk))
    pip_id = next(i for i, row in app.state.catalog.items.items() if row.get("method") == "pip")
    git_id = next(i for i, row in app.state.catalog.items.items() if row.get("method") == "git")
    app.state.state.update_record(pip_id, status="completed")
    with TestClient(app, headers=AUTH) as client:
        assert client.post(f"/api/items/{git_id}/relock").status_code == 400
        assert client.post("/api/items/nope/relock").status_code == 404
        saved = client.post("/api/settings", json={"wheel_platform": "manylinux2014_x86_64"})
        assert saved.status_code == 200
        assert app.state.state.settings()["wheel_platform"] == "manylinux2014_x86_64"
        assert client.post("/api/settings", json={"wheel_platform": "plan9"}).status_code == 400
        assert app.state.state.snapshot()["items"][pip_id]["status"] == "completed"
        assert client.post(f"/api/items/{pip_id}/relock").status_code == 200
        assert app.state.state.snapshot()["items"][pip_id]["status"] in {"queued", "downloading"}
