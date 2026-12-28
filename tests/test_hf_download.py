"""In-process Hugging Face downloads, filtering, resume, revision pins, and prereq status."""

import time
from pathlib import Path

from app.config import ROOT
from app.downloaders import DownloadSpec, RealDownloader, build_spec
from app.hf_download import HfDownloadHandle, huggingface_hub_available, snapshot_kwargs
from app.main import create_app
from app.prereqs import HF_PACKAGES, PrereqChecker, TokenStore
from app.second_opinion import run_second_opinion
from app.throttle import RateLimiter
from tests.conftest import make_config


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
    return progress


def test_snapshot_kwargs_keep_filters_revision_and_token(tmp_path):
    spec = _spec(
        tmp_path,
        method="hf_files",
        include=["*Q4_K_M*", "mmproj*"],
        exclude=["*.bin"],
        revision="a" * 40,
        repo_type="dataset",
    )
    kwargs = snapshot_kwargs(spec, "hf_secret")
    assert kwargs["repo_id"] == "acme/model"
    assert kwargs["allow_patterns"] == ["*Q4_K_M*", "mmproj*"]
    assert kwargs["ignore_patterns"] == ["*.bin"]
    assert kwargs["revision"] == "a" * 40
    assert kwargs["repo_type"] == "dataset"
    assert kwargs["token"] == "hf_secret"
    assert kwargs["local_dir"] == spec.dest
    plain = snapshot_kwargs(_spec(tmp_path), None)
    assert "repo_type" not in plain and plain["revision"] == "main" and plain["token"] is None


def test_real_downloader_uses_in_process_snapshot(tmp_path):
    seen = []

    def fake_snapshot(**kwargs):
        seen.append(kwargs)
        dest = Path(kwargs["local_dir"])
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "config.json").write_text("{}", encoding="utf-8")
        return str(dest)

    spec = _spec(tmp_path, include=["*.json"], revision="b" * 40)
    handle = RealDownloader(hf_snapshot=fake_snapshot).start(spec, RateLimiter(_Clock()), "hf_secret")
    progress = _wait(handle)
    assert progress.finished and not progress.failed
    assert seen[0]["allow_patterns"] == ["*.json"]
    assert seen[0]["revision"] == "b" * 40
    assert seen[0]["token"] == "hf_secret"
    assert "hf_secret" not in " ".join(progress.logs)
    assert (Path(spec.dest) / "config.json").is_file()


def test_resume_retries_after_a_partial_download(tmp_path):
    calls = []

    def fake_snapshot(**kwargs):
        dest = Path(kwargs["local_dir"])
        cache = dest / ".cache" / "huggingface" / "download"
        cache.mkdir(parents=True, exist_ok=True)
        marker = cache / "weights.incomplete"
        calls.append("resume" if marker.exists() else "start")
        if not marker.exists():
            marker.write_bytes(b"partial")
            raise ConnectionError("connection reset by peer")
        (dest / "weights.bin").write_bytes(b"complete")
        marker.unlink()
        return str(dest)

    spec = _spec(tmp_path)
    first = _wait(HfDownloadHandle(spec, RateLimiter(_Clock()), None, snapshot=fake_snapshot))
    assert first.failed and first.transient
    assert calls == ["start"]
    second = _wait(HfDownloadHandle(spec, RateLimiter(_Clock()), None, snapshot=fake_snapshot))
    assert second.finished
    assert calls == ["start", "resume"]
    assert any("Resuming" in line for line in second.logs)
    assert (Path(spec.dest) / "weights.bin").read_bytes() == b"complete"


def test_pause_and_cancel_stop_the_worker(tmp_path):
    started = []

    def fake_snapshot(**kwargs):
        started.append(True)
        bar = kwargs["tqdm_class"]()
        for _ in range(200):
            bar.update(1)
            time.sleep(0.01)
        return kwargs["local_dir"]

    paused = HfDownloadHandle(_spec(tmp_path / "pause"), RateLimiter(_Clock()), None, snapshot=fake_snapshot)
    deadline = time.time() + 2
    while not started and time.time() < deadline:
        time.sleep(0.01)
    paused.pause()
    progress = _wait(paused)
    assert progress.paused and not progress.finished

    started.clear()
    cancelled = HfDownloadHandle(_spec(tmp_path / "cancel"), RateLimiter(_Clock()), None, snapshot=fake_snapshot)
    deadline = time.time() + 2
    while not started and time.time() < deadline:
        time.sleep(0.01)
    cancelled.cancel()
    progress = _wait(cancelled)
    assert progress.cancelled and not progress.finished


def test_gated_error_is_permanent(tmp_path):
    class GatedRepoError(Exception):
        pass

    def fake_snapshot(**kwargs):
        raise GatedRepoError("401 gated")

    progress = _wait(HfDownloadHandle(_spec(tmp_path), RateLimiter(_Clock()), None, snapshot=fake_snapshot))
    assert progress.failed and progress.transient is False
    assert "gated" in (progress.error or "")


def test_hf_prereq_is_ready_when_huggingface_hub_imports(monkeypatch):
    monkeypatch.setattr("app.hf_download.huggingface_hub_available", lambda: True)
    monkeypatch.setattr("app.hf_download.huggingface_hub_path", lambda: "/bundle/huggingface_hub/__init__.py")
    monkeypatch.setattr("app.installers.find_hf_binary", lambda: None)
    checker = PrereqChecker(TokenStore(), runner=lambda argv: (1, "", "not logged in"))
    status = checker.check(force=True)
    assert status["hf"]["ok"] is True
    assert "huggingface_hub" in (status["hf"]["path"] or "")
    assert status["hf_login"]["ok"] is False


def test_hf_prereq_fails_when_only_the_cli_is_on_path(monkeypatch):
    monkeypatch.setattr("app.hf_download.huggingface_hub_available", lambda: False)
    monkeypatch.setattr("app.installers.find_hf_binary", lambda: "/venv/bin/hf")
    checker = PrereqChecker(TokenStore(), runner=lambda argv: (1, "", "not logged in"))
    status = checker.check(force=True)
    assert status["hf"]["ok"] is False
    assert status["hf"]["path"] == "/venv/bin/hf"
    assert "huggingface_hub" in status["hf"]["detail"]


def test_hf_packages_are_runtime_dependencies():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    for package in HF_PACKAGES:
        assert package in text and package in req
    assert huggingface_hub_available()


def test_setup_check_does_not_require_the_hf_cli(tmp_path):
    from app.setup_check import setup_check

    item = {"id": "a", "name": "a", "method": "hf_snapshot", "src": "org/a", "size_bytes_est": 10}
    prereqs = {
        "hf": {"ok": True, "fix": ""},
        "git": {"ok": True, "fix": ""},
        "git_lfs": {"ok": True, "fix": ""},
        "curl": {"ok": True, "fix": ""},
        "docker": {"ok": True, "fix": ""},
        "hf_login": {"ok": True},
    }
    result = setup_check([item], {}, prereqs, str(tmp_path), fs_probe=lambda _: "ext4")
    assert result["ok"] and result["missing_tools"] == []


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
    monkeypatch.setattr("huggingface_hub.HfApi", None)  # unused when runner is injected
    outcome = run_second_opinion(item, str(tmp_path), None, Runner())
    assert outcome["status"] == "ok"
    assert seen[0][0] == "/opt/venv/bin/hf"


def test_queue_records_revision_from_in_process_download(tmp_path, clock, disk):
    def fake_snapshot(**kwargs):
        dest = Path(kwargs["local_dir"])
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "README.txt").write_text("ok\n", encoding="utf-8")
        return str(dest)

    def fetch(url, token=None):
        return {"sha": "c" * 40, "oid": "c" * 40}

    app = create_app(
        make_config(
            tmp_path,
            clock=clock,
            disk=disk,
            fake_downloads=False,
            downloader=RealDownloader(hf_snapshot=fake_snapshot),
            checksum_fetch=fetch,
            settings={"auto_verify_checksums": False},
        )
    )
    item = next(row for row in app.state.catalog.items.values() if row["method"] == "hf_snapshot")
    queue = app.state.queue
    queue.enqueue([item["id"]], confirm_space=True)
    for _ in range(30):
        queue.tick()
        if queue.state.record(item["id"])["status"] in {"completed", "failed"}:
            break
    record = queue.state.record(item["id"])
    assert record["status"] == "completed"
    spec = build_spec(item, app.state.state.base_dir, {})
    assert Path(spec.dest).is_dir()


class _Clock:
    def monotonic(self) -> float:
        return time.monotonic()
