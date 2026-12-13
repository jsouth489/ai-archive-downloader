"""Hand-off of archived models to Ollama, LM Studio and llama.cpp, with fake runners."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.routes import runtimes as runtime_routes
from app.runtimes import HandoffError, Runtimes, ollama_name, scan_item
from tests.conftest import AUTH, make_config

ITEM = {"id": "s01-003", "name": "Qwen4-35B-A3B Q4_K_M GGUF", "maker": "Qwen", "leaf": "Qwen4-35B-A3B-GGUF", "relpath": "01-llms/Qwen4-35B-A3B-GGUF"}


def _fill(base: Path) -> Path:
    folder = base / "01-llms" / "Qwen4-35B-A3B-GGUF"
    (folder / "big").mkdir(parents=True)
    (folder / "model-Q4_K_M.gguf").write_bytes(b"GGUF" + b"\0" * 10)
    (folder / "mmproj-F16.gguf").write_bytes(b"GGUF")
    for n in (1, 2, 3):
        (folder / "big" / f"model-Q8_0-0000{n}-of-00003.gguf").write_bytes(b"GGUF" + b"\0" * n)
    (folder / ".git").mkdir()
    (folder / ".git" / "skip.gguf").write_bytes(b"x")
    weights = folder / "full"
    weights.mkdir()
    (weights / "config.json").write_text("{}")
    (weights / "model.safetensors").write_bytes(b"x")
    return folder


class FakeRunner:
    def __init__(self, code=0):
        self.code = code
        self.calls = []

    def __call__(self, argv, timeout=1800):
        self.calls.append(argv)
        return self.code, "success", ""


def _runtimes(tmp_path, base, which=None, runner=None, settings=None):
    found = which if which is not None else {"ollama": "/usr/bin/ollama"}
    return Runtimes(tmp_path / "data", lambda: str(base), lambda: settings or {}, runner=runner or FakeRunner(), which=lambda name: found.get(name))


def test_scan_finds_gguf_first_shard_projector_and_weights(tmp_path):
    base = tmp_path / "nas"
    _fill(base)
    found = scan_item(ITEM, str(base))
    files = {row["file"]: row for row in found["gguf"]}
    assert set(files) == {"model-Q4_K_M.gguf", "big/model-Q8_0-00001-of-00003.gguf"}
    assert files["big/model-Q8_0-00001-of-00003.gguf"]["shards"] == 3
    assert files["big/model-Q8_0-00001-of-00003.gguf"]["bytes"] == 12 + 6
    assert found["projectors"] == ["mmproj-F16.gguf"]
    assert found["safetensors_dirs"] == ["full"]
    assert scan_item({**ITEM, "relpath": "missing"}, str(base))["gguf"] == []
    assert scan_item({**ITEM, "relpath": "../outside"}, str(base))["gguf"] == []


def test_ollama_name_rules():
    assert ollama_name("Qwen4 35B (Q4_K_M)!") == "qwen4-35b-q4_k_m"
    assert ollama_name("---") == "archived-model"
    assert len(ollama_name("a" * 200)) == 80


def test_ollama_handoff_writes_modelfile_outside_archive_and_runs_create(tmp_path):
    base = tmp_path / "nas"
    folder = _fill(base)
    runner = FakeRunner()
    rt = _runtimes(tmp_path, base, runner=runner)
    result = rt.handoff(ITEM, "model-Q4_K_M.gguf", "ollama")
    assert result["ok"] and result["ran"]
    modelfile = Path(result["modelfile"])
    assert modelfile.parent == tmp_path / "data" / "runtimes" / "s01-003"
    assert base not in modelfile.parents
    assert modelfile.read_text().strip() == "FROM " + (folder / "model-Q4_K_M.gguf").resolve().as_posix()
    assert runner.calls == [["ollama", "create", "model-q4_k_m", "-f", str(modelfile)]]
    named = rt.handoff(ITEM, "big/model-Q8_0-00001-of-00003.gguf", "ollama", name="My Model")
    assert named["name"] == "my-model"
    failed = _runtimes(tmp_path, base, runner=FakeRunner(code=1)).handoff(ITEM, "model-Q4_K_M.gguf", "ollama")
    assert not failed["ok"] and failed["exit_code"] == 1


def test_ollama_missing_shows_the_command(tmp_path):
    base = tmp_path / "nas"
    _fill(base)
    runner = FakeRunner()
    result = _runtimes(tmp_path, base, which={}, runner=runner).handoff(ITEM, "model-Q4_K_M.gguf", "ollama")
    assert not result["ok"] and not result["ran"] and "ollama create" in result["command"]
    assert runner.calls == []


def test_modelfile_quotes_paths_with_spaces(tmp_path):
    base = tmp_path / "AI Archive"
    _fill(base)
    result = _runtimes(tmp_path, base).handoff(ITEM, "model-Q4_K_M.gguf", "ollama")
    assert Path(result["modelfile"]).read_text().startswith('FROM "')


def test_lmstudio_links_never_copies(tmp_path):
    base = tmp_path / "nas"
    folder = _fill(base)
    lm = tmp_path / "lmstudio" / "models"
    lm.mkdir(parents=True)
    rt = _runtimes(tmp_path, base, settings={"lmstudio_models_dir": str(lm)})
    result = rt.handoff(ITEM, "big/model-Q8_0-00001-of-00003.gguf", "lmstudio")
    assert result["ok"]
    destination = lm / "Qwen" / "Qwen4-35B-A3B-GGUF"
    names = sorted(p.name for p in destination.iterdir())
    assert names == ["mmproj-F16.gguf", "model-Q8_0-00001-of-00003.gguf", "model-Q8_0-00002-of-00003.gguf", "model-Q8_0-00003-of-00003.gguf"]
    linked = destination / "model-Q8_0-00002-of-00003.gguf"
    assert linked.samefile(folder / "big" / "model-Q8_0-00002-of-00003.gguf")
    assert result["method"] in {"hard link", "symbolic link"}
    again = rt.handoff(ITEM, "big/model-Q8_0-00001-of-00003.gguf", "lmstudio")
    assert again["method"] == "already linked"
    other = destination / "model-Q4_K_M.gguf"
    other.write_bytes(b"different")
    with pytest.raises(HandoffError, match="left alone"):
        rt.handoff(ITEM, "model-Q4_K_M.gguf", "lmstudio")
    assert other.read_bytes() == b"different"


def test_lmstudio_folder_missing_is_explained(tmp_path, monkeypatch):
    base = tmp_path / "nas"
    _fill(base)
    monkeypatch.setattr("app.runtimes.default_lmstudio_dir", lambda: tmp_path / "nowhere")
    with pytest.raises(HandoffError, match="Open LM Studio once"):
        _runtimes(tmp_path, base).handoff(ITEM, "model-Q4_K_M.gguf", "lmstudio")


def test_llamacpp_returns_command_only(tmp_path):
    base = tmp_path / "nas"
    folder = _fill(base)
    runner = FakeRunner()
    result = _runtimes(tmp_path, base, runner=runner).handoff(ITEM, "model-Q4_K_M.gguf", "llamacpp")
    assert not result["ran"] and runner.calls == []
    assert result["argv"] == ["llama-server", "-m", str((folder / "model-Q4_K_M.gguf").resolve()), "--mmproj", str((folder / "mmproj-F16.gguf").resolve())]


def test_handoff_rejects_unknown_files_and_targets(tmp_path):
    base = tmp_path / "nas"
    _fill(base)
    rt = _runtimes(tmp_path, base)
    with pytest.raises(HandoffError):
        rt.handoff(ITEM, "../../../etc/passwd", "llamacpp")
    with pytest.raises(HandoffError):
        rt.handoff(ITEM, "mmproj-F16.gguf", "llamacpp")
    with pytest.raises(HandoffError):
        rt.handoff(ITEM, "model-Q4_K_M.gguf", "vllm")


def test_detect(tmp_path):
    lm = tmp_path / "lm"
    lm.mkdir()
    rt = _runtimes(tmp_path, tmp_path, which={"llama-server": "/x/llama-server", "lms": "/x/lms"}, settings={"lmstudio_models_dir": str(lm)})
    assert rt.detect() == {"ollama": False, "lms": True, "llama_server": True, "lmstudio_dir": str(lm), "lmstudio_dir_exists": True}


def test_routes_list_archived_items_and_hand_off(tmp_path):
    config = make_config(tmp_path)
    app = create_app(config)
    runner = FakeRunner()
    app.state.runtimes = Runtimes(config.data_dir, lambda: app.state.state.base_dir, app.state.state.settings, runner=runner, which=lambda n: "/bin/ollama" if n == "ollama" else None)
    if not any(getattr(route, "path", "") == "/api/runtimes" for route in app.routes):
        runtime_routes.register(app)
    item = app.state.catalog.get("s01-003")
    folder = Path(config.base_dir, *item["relpath"].split("/"))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "Qwen4-Q4_K_M.gguf").write_bytes(b"GGUF")
    with TestClient(app, headers=AUTH) as client:
        assert client.get("/api/runtimes").json()["items"] == []
        app.state.state.update_record("s01-003", status="completed")
        listing = client.get("/api/runtimes").json()
        assert listing["runtimes"]["ollama"] is True
        row = next(r for r in listing["items"] if r["id"] == "s01-003")
        assert [g["file"] for g in row["gguf"]] == ["Qwen4-Q4_K_M.gguf"]
        done = client.post("/api/runtimes/handoff", json={"item_id": "s01-003", "file": "Qwen4-Q4_K_M.gguf", "target": "ollama"})
        assert done.status_code == 200 and done.json()["ok"]
        assert runner.calls and runner.calls[0][:3] == ["ollama", "create", "qwen4-q4_k_m"]
        assert client.post("/api/runtimes/handoff", json={"item_id": "s01-003", "file": "nope.gguf", "target": "ollama"}).status_code == 400
        assert client.post("/api/runtimes/handoff", json={"item_id": "zzz", "file": "a.gguf", "target": "ollama"}).status_code == 404
    assert os.path.isdir(config.data_dir / "runtimes" / "s01-003")
