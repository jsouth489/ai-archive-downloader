"""P2-9: the offline smoke check runs only local checks and opens no socket."""

import hashlib
import io
import json
import os
import socket
import struct
import tarfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.cli import main
from app.main import create_app
from app.smoke import REPORT_NAME, run_smoke, summary_lines
from app.wheels import write_lock
from tests.conftest import AUTH, make_config

DIGEST = "sha256:" + "b" * 64


def write_tiny_gguf(path: Path) -> None:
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


def _entry(base: Path, rel: str) -> dict:
    data = (base / rel).read_bytes()
    return {"path": rel, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}


def _archive(base: Path, pointer: bool = False, docker_digest: str = DIGEST) -> Path:
    (base / "01-llms" / "model").mkdir(parents=True)
    write_tiny_gguf(base / "01-llms" / "model" / "weights.gguf")
    repo = base / "05-tools" / "tool"
    repo.mkdir(parents=True)
    (repo / ".gitattributes").write_text("*.bin filter=lfs diff=lfs merge=lfs -text\n", encoding="utf-8")
    body = b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"c" * 64 + b"\nsize 12\n" if pointer else b"real bytes"
    (repo / "data.bin").write_bytes(body)
    wheels = base / "06-python" / "wheels"
    wheels.mkdir(parents=True)
    (wheels / "demo-1.0-py3-none-any.whl").write_bytes(b"wheel")
    write_lock(wheels, "3.12", "win_amd64")
    tar_bytes = io.BytesIO()
    with tarfile.open(fileobj=tar_bytes, mode="w") as archive:
        info = tarfile.TarInfo("manifest.json")
        payload = b"[]"
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    (base / "07-images").mkdir()
    (base / "07-images" / "app.tar").write_bytes(tar_bytes.getvalue())
    (base / "08-installers").mkdir()
    (base / "08-installers" / "setup.exe").write_bytes(b"installer")
    items = [
        {"id": "m", "method": "hf_snapshot", "status": "completed", "relpath": "01-llms/model", "files": [_entry(base, "01-llms/model/weights.gguf")]},
        {"id": "g", "method": "git", "status": "completed", "relpath": "05-tools/tool", "files": [_entry(base, "05-tools/tool/data.bin")]},
        {"id": "p", "method": "pip", "status": "completed", "relpath": "06-python/wheels", "files": [_entry(base, "06-python/wheels/demo-1.0-py3-none-any.whl")]},
        {"id": "d", "method": "docker", "status": "completed", "relpath": "07-images/app.tar", "resolved_revision": docker_digest, "files": [_entry(base, "07-images/app.tar")]},
        {"id": "i", "method": "manual", "status": "manual", "relpath": "08-installers/setup.exe", "files": [_entry(base, "08-installers/setup.exe")]},
    ]
    (base / "ARCHIVE-MANIFEST.json").write_text(json.dumps({"format": "offline-ai-archive-manifest-v5", "items": items}), encoding="utf-8")
    return base


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the smoke check opened a socket")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def test_a_good_archive_passes_without_the_network(tmp_path, no_network):
    base = _archive(tmp_path / "nas")
    result = run_smoke(str(base))
    assert result["ok"], result
    assert {check["name"]: check["checked"] for check in result["checks"]} == {
        "manifest": 5, "lfs_pointers": 1, "wheel_locks": 1, "docker_tars": 1, "installers": 1, "gguf_run": 1,
    }
    gguf = next(check for check in result["checks"] if check["name"] == "gguf_run")
    assert gguf["ok"]


def test_an_lfs_pointer_fails(tmp_path, no_network):
    result = run_smoke(str(_archive(tmp_path / "nas", pointer=True)))
    lfs = next(check for check in result["checks"] if check["name"] == "lfs_pointers")
    assert not result["ok"] and not lfs["ok"] and "data.bin" in lfs["problems"][0]


def test_a_changed_wheel_and_a_missing_digest_fail(tmp_path, no_network):
    base = _archive(tmp_path / "nas", docker_digest="")
    (base / "06-python" / "wheels" / "demo-1.0-py3-none-any.whl").write_bytes(b"other")
    result = run_smoke(str(base))
    by_name = {check["name"]: check for check in result["checks"]}
    assert not by_name["wheel_locks"]["ok"] and "does not match the lock" in by_name["wheel_locks"]["problems"][0]
    assert not by_name["docker_tars"]["ok"] and "digest" in by_name["docker_tars"]["problems"][0]
    assert not by_name["manifest"]["ok"]


def test_cli_exit_codes_and_report(tmp_path, capsys, no_network, monkeypatch):
    monkeypatch.setattr("app.gguf_smoke.find_runtime", lambda which=None: ("llamacpp", "llama-cli"))
    monkeypatch.setattr("app.gguf_smoke._run", lambda argv, timeout=60: (0, "offline", ""))
    base = _archive(tmp_path / "nas")
    data = tmp_path / "appdata"
    assert main(["--data-dir", str(data), "smoke", "--archive", str(base), "--offline", "--report"]) == 0
    assert "Archive is consistent." in capsys.readouterr().out
    assert json.loads((data / REPORT_NAME).read_text(encoding="utf-8"))["ok"] is True
    assert not (base / REPORT_NAME).exists()
    (base / "07-images" / "app.tar").write_bytes(b"")
    assert main(["smoke", "--archive", str(base), "--offline"]) == 1
    assert main(["smoke", "--archive", str(tmp_path / "missing"), "--offline"]) == 2


def test_integrity_button_runs_the_same_check(tmp_path):
    _archive(tmp_path / "nas")
    app = create_app(make_config(tmp_path))
    with TestClient(app, headers=AUTH) as client:
        result = client.post("/api/manifest/smoke").json()
    assert result["ok"] and len(result["checks"]) == 6
    assert Path(app.state.config.data_dir, REPORT_NAME).is_file()


def test_gguf_run_fails_when_the_header_is_unreadable(tmp_path, no_network):
    base = _archive(tmp_path / "nas")
    (base / "01-llms" / "model" / "weights.gguf").write_bytes(b"not a gguf")
    result = run_smoke(str(base), gguf_which=lambda _name: None)
    gguf = next(check for check in result["checks"] if check["name"] == "gguf_run")
    assert not result["ok"] and not gguf["ok"]
    assert "not a readable GGUF" in gguf["problems"][0]


def _gguf(result: dict) -> dict:
    return next(check for check in result["checks"] if check["name"] == "gguf_run")


def test_a_model_is_not_a_pass_when_nothing_could_load_it(tmp_path, no_network):
    base = _archive(tmp_path / "nas")
    result = run_smoke(str(base), gguf_which=lambda _name: None)
    gguf = _gguf(result)
    assert result["ok"] and gguf["ok"], "nothing failed"
    assert gguf["state"] == "not tested" and gguf["loaded"] == 0 and gguf["untested"] == 1
    assert "header only, not loaded" in gguf["detail"]
    lines = summary_lines(result)
    assert any(line.startswith("NOT TESTED") and "gguf_run" in line for line in lines)
    assert not any(line.startswith("PASS") and "gguf_run" in line for line in lines)
    assert "consistent" not in lines[-1] and "not loaded" in lines[-1]
    assert result["message"] == lines[-1]


def test_a_model_above_the_size_limit_is_reported_as_not_loaded(tmp_path, no_network, monkeypatch):
    base = _archive(tmp_path / "nas")
    big = base / "01-llms" / "model" / "big.gguf"
    write_tiny_gguf(big)
    big.write_bytes(big.read_bytes() + b"\0" * 500)
    loaded = []

    def load(path):
        loaded.append(path.name)
        return {"ok": True, "runner": "llamacpp"}

    limit = (base / "01-llms" / "model" / "weights.gguf").stat().st_size
    monkeypatch.setattr("app.gguf_smoke.max_invoke_bytes", lambda: limit)
    gguf = _gguf(run_smoke(str(base), gguf_runner=load))
    assert loaded == ["weights.gguf"]
    assert gguf["state"] == "partly tested" and gguf["loaded"] == 1 and gguf["untested"] == 1
    assert "1 loaded with llamacpp" in gguf["detail"] and "1 header only, not loaded" in gguf["detail"]


def test_a_loaded_model_is_a_pass(tmp_path, no_network):
    result = run_smoke(str(_archive(tmp_path / "nas")), gguf_runner=lambda path: {"ok": True, "runner": "llamacpp"})
    assert _gguf(result)["state"] == "pass" and result["untested"] == 0
    assert summary_lines(result)[-1] == "Archive is consistent."


def test_the_runtime_gets_no_keyboard(monkeypatch):
    import subprocess

    from app import gguf_smoke

    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(gguf_smoke.subprocess, "run", fake_run)
    gguf_smoke._run(["llama-cli"])
    assert seen["stdin"] is subprocess.DEVNULL


def test_gguf_run_invokes_llama_cli_when_it_is_on_path(tmp_path, no_network):
    base = _archive(tmp_path / "nas")
    calls = []

    def fake_which(name):
        return "/usr/bin/llama-cli" if name in {"llama-cli", "llama-cli.exe"} else None

    def fake_command(argv, timeout=60):
        calls.append(argv)
        return 0, "offline", ""

    from app.gguf_smoke import check_gguf_run
    from app.smoke import _items

    items = _items(str(base))
    check = check_gguf_run(str(base), items, which=fake_which, command_runner=fake_command)
    assert check["ok"] and calls and calls[0][0] == "/usr/bin/llama-cli"
    assert "-m" in calls[0] and "-n" in calls[0]


def test_end_to_end_gguf_run_when_runtime_and_model_are_available(tmp_path):
    binary = shutil_which_runtime()
    model = os.environ.get("AI_ARCHIVE_SMOKE_GGUF")
    if not binary or not model:
        pytest.skip("llama.cpp or Ollama and AI_ARCHIVE_SMOKE_GGUF are needed for the end-to-end run")
    from app.gguf_smoke import invoke_gguf

    result = invoke_gguf(Path(model))
    assert result["ok"], result


def shutil_which_runtime():
    import shutil

    for name in ("llama-cli", "llama", "ollama"):
        path = shutil.which(name)
        if path:
            return path
    return None
