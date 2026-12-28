"""In-process Hugging Face downloads, filtering, resume, revision pins, and prereq status."""

import time
from pathlib import Path

from app.downloaders import DownloadSpec, RealDownloader
from app.hf_download import HfHubHandle, _keep, huggingface_hub_ready
from app.prereqs import PrereqChecker, TokenStore
from app.second_opinion import run_second_opinion
from app.throttle import RateLimiter
from tests.conftest import FakeClock


def _spec(tmp_path, **overrides) -> DownloadSpec:
    dest = tmp_path / "model"
    values = dict(
        item_id="hf-one",
        method="hf_snapshot",
        dest=str(dest),
        is_file=False,
        label="Demo",
        repo_id="acme/model",
        include=[],
        exclude=[],
        repo_type="model",
    )
    values.update(overrides)
    return DownloadSpec(**values)


def _wait(handle, timeout=2.0):
    deadline = time.time() + timeout
    progress = handle.poll()
    while time.time() < deadline and not (progress.finished or progress.failed or progress.cancelled or progress.paused):
        time.sleep(0.01)
        progress = handle.poll()
    if hasattr(handle, "join"):
        handle.join(timeout=1)
        progress = handle.poll()
    return progress


def test_include_and_exclude_filters_keep_matching_files():
    assert _keep("model-Q4_K_M.gguf", ["*Q4_K_M*"], [])
    assert not _keep("model-Q8_0.gguf", ["*Q4_K_M*"], [])
    assert not _keep("weights.bin", [], ["*.bin"])
    assert _keep("config.json", [], ["*.bin"])


def test_real_downloader_uses_the_bundled_library(tmp_path):
    handle = RealDownloader().start(_spec(tmp_path), RateLimiter(FakeClock()), None)
    assert isinstance(handle, HfHubHandle)
    handle.cancel()
    _wait(handle)


def test_hub_handle_passes_filters_revision_and_token(tmp_path, monkeypatch):
    listed = []
    downloaded = []

    class Api:
        def __init__(self, token=None):
            self.token = token

        def list_repo_files(self, repo_id, repo_type, revision):
            listed.append({"repo_id": repo_id, "repo_type": repo_type, "revision": revision, "token": self.token})
            return ["config.json", "model-Q4_K_M.gguf", "model-Q8_0.gguf", "weights.bin"]

    def fake_download(**kwargs):
        downloaded.append(kwargs)
        dest = Path(kwargs["local_dir"]) / kwargs["filename"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(kwargs["filename"], encoding="utf-8")
        return str(dest)

    monkeypatch.setattr("huggingface_hub.HfApi", Api)
    monkeypatch.setattr("huggingface_hub.hf_hub_download", fake_download)
    spec = _spec(tmp_path, method="hf_files", include=["*Q4_K_M*", "config.json"], exclude=["*.bin"], revision="b" * 40)
    progress = _wait(HfHubHandle(spec, "hf_secret"))
    assert progress.finished and not progress.failed
    assert listed[0]["revision"] == "b" * 40
    assert listed[0]["token"] == "hf_secret"
    names = [row["filename"] for row in downloaded]
    assert names == ["config.json", "model-Q4_K_M.gguf"]
    assert all(row["revision"] == "b" * 40 and row["token"] == "hf_secret" for row in downloaded)
    assert "hf_secret" not in " ".join(progress.logs)


def test_resume_retries_after_a_partial_download(tmp_path, monkeypatch):
    calls = []

    class Api:
        def __init__(self, token=None):
            pass

        def list_repo_files(self, repo_id, repo_type, revision):
            return ["weights.bin"]

    def fake_download(**kwargs):
        dest = Path(kwargs["local_dir"])
        dest.mkdir(parents=True, exist_ok=True)
        marker = dest / "weights.bin.incomplete"
        calls.append("resume" if marker.exists() else "start")
        if not marker.exists():
            marker.write_bytes(b"partial")
            raise ConnectionError("connection reset by peer")
        (dest / "weights.bin").write_bytes(b"complete")
        marker.unlink()
        return str(dest / "weights.bin")

    monkeypatch.setattr("huggingface_hub.HfApi", Api)
    monkeypatch.setattr("huggingface_hub.hf_hub_download", fake_download)
    spec = _spec(tmp_path)
    first = _wait(HfHubHandle(spec, None))
    assert first.failed and first.transient
    assert calls == ["start"]
    second = _wait(HfHubHandle(spec, None))
    assert second.finished
    assert calls == ["start", "resume"]
    assert (Path(spec.dest) / "weights.bin").read_bytes() == b"complete"


def test_pause_and_cancel_stop_between_files(tmp_path, monkeypatch):
    started = []

    class Api:
        def __init__(self, token=None):
            pass

        def list_repo_files(self, repo_id, repo_type, revision):
            return ["a.bin", "b.bin"]

    def fake_download(**kwargs):
        started.append(kwargs["filename"])
        time.sleep(0.05)
        dest = Path(kwargs["local_dir"]) / kwargs["filename"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"x")
        return str(dest)

    monkeypatch.setattr("huggingface_hub.HfApi", Api)
    monkeypatch.setattr("huggingface_hub.hf_hub_download", fake_download)

    paused = HfHubHandle(_spec(tmp_path / "pause"), None)
    deadline = time.time() + 2
    while not started and time.time() < deadline:
        time.sleep(0.01)
    paused.pause()
    progress = _wait(paused)
    assert progress.paused and not progress.finished

    started.clear()
    cancelled = HfHubHandle(_spec(tmp_path / "cancel"), None)
    deadline = time.time() + 2
    while not started and time.time() < deadline:
        time.sleep(0.01)
    cancelled.cancel()
    progress = _wait(cancelled)
    assert progress.cancelled and not progress.finished


def test_gated_error_is_permanent(tmp_path, monkeypatch):
    class Api:
        def __init__(self, token=None):
            pass

        def list_repo_files(self, repo_id, repo_type, revision):
            raise RuntimeError("401 gated")

    monkeypatch.setattr("huggingface_hub.HfApi", Api)
    progress = _wait(HfHubHandle(_spec(tmp_path), None))
    assert progress.failed and progress.transient is False
    assert "gated" in (progress.error or "")


def test_hf_prereq_is_ready_when_huggingface_hub_imports(monkeypatch):
    monkeypatch.setattr("app.hf_download.huggingface_hub_ready", lambda: True)
    monkeypatch.setattr("app.installers.find_hf_binary", lambda: None)
    checker = PrereqChecker(TokenStore(), runner=lambda argv: (1, "", "not logged in"))
    status = checker.check(force=True)
    assert status["hf"]["ok"] is True
    assert status["hf"]["path"] == "huggingface_hub"
    assert huggingface_hub_ready()


def test_second_opinion_uses_huggingface_hub_when_no_runner(tmp_path, monkeypatch):
    folder = tmp_path / "01-llms" / "model"
    folder.mkdir(parents=True)
    item = {"id": "hf-one", "method": "hf_snapshot", "src": "acme/model", "relpath": "01-llms/model", "resolved_revision": "c" * 40}

    class Result:
        mismatches = []

    class Api:
        def verify_repo_checksums(self, **kwargs):
            assert kwargs["repo_id"] == "acme/model"
            assert kwargs["local_dir"] == str(folder)
            assert kwargs["revision"] == "c" * 40
            assert kwargs["token"] == "hf_secret"
            return Result()

    monkeypatch.setattr("huggingface_hub.HfApi", lambda: Api())
    outcome = run_second_opinion(item, str(tmp_path), "hf_secret")
    assert outcome["status"] == "ok"
    assert "huggingface_hub" in outcome["detail"]


def test_second_opinion_cli_fallback_uses_find_hf_binary(tmp_path, monkeypatch):
    folder = tmp_path / "01-llms" / "model"
    folder.mkdir(parents=True)
    item = {"id": "hf-one", "method": "hf_snapshot", "src": "acme/model", "relpath": "01-llms/model"}
    seen = []

    class Runner:
        def run(self, argv, env, timeout):
            seen.append(argv)
            return 0, "ok"

    monkeypatch.setattr("app.installers.find_hf_binary", lambda: "/opt/venv/bin/hf")
    outcome = run_second_opinion(item, str(tmp_path), None, Runner())
    assert outcome["status"] == "ok"
    assert seen[0][0] == "/opt/venv/bin/hf"
