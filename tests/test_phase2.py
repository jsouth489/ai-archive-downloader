"""Phase 2: verify off the lock, fewer state writes, cached sizes, and checksum fixes."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.checksums import _hf_files, _next_link, default_fetch, tree_ref
from app.disk import SystemDisk
from app.downloaders import DownloadSpec, GitCheckoutHandle, RecordingRunner
from app.main import create_app
from app.state import StateStore
from tests.conftest import git_args, make_config
from tests.test_v4 import BAD, STUB_SHA, _http_item, _release_fetch


def _app(tmp_path, clock, disk, digest):
    app = create_app(
        make_config(
            tmp_path,
            clock=clock,
            disk=disk,
            fake_polls=1,
            checksum_fetch=_release_fetch(digest),
            settings={"checksum_max_retries": 1, "max_concurrent": 1, "auto_verify_checksums": True},
        )
    )
    app.state.custom.add_item(_http_item())
    return app


def test_verify_runs_on_the_worker_and_completes(tmp_path, clock, disk):
    app = _app(tmp_path, clock, disk, STUB_SHA)
    queue = app.state.queue
    seen_verifying = threading.Event()
    pool = ThreadPoolExecutor(max_workers=1)

    class GatedPool:
        """Holds the check until the test has seen the verifying status, so a fast runner cannot skip past it."""

        def submit(self, fn, *args, **kwargs):
            def run():
                seen_verifying.wait(10)
                return fn(*args, **kwargs)

            return pool.submit(run)

        def shutdown(self, wait=True):
            pool.shutdown(wait=wait)

    queue._verifier = GatedPool()
    queue.enqueue(["custom-checksum"], confirm_space=True)
    seen = set()
    deadline = time.time() + 10
    while time.time() < deadline:
        queue.tick()
        status = queue.state.record("custom-checksum").get("status")
        seen.add(status)
        if status == "verifying":
            seen_verifying.set()
        if status == "completed":
            break
        time.sleep(0.02)
    seen_verifying.set()
    queue._verifier.shutdown(wait=True)
    record = queue.state.record("custom-checksum")
    assert record["status"] == "completed"
    assert record["checksum_status"] == "verified"
    assert "verifying" in seen


def test_cancel_during_verify_is_respected(tmp_path, clock, disk):
    app = _app(tmp_path, clock, disk, STUB_SHA)
    queue = app.state.queue
    gate = ThreadPoolExecutor(max_workers=1)
    blocker = gate.submit(time.sleep, 0.3)
    queue._verifier = gate
    queue.enqueue(["custom-checksum"], confirm_space=True)
    for _ in range(6):
        queue.tick()
        if queue.state.record("custom-checksum").get("status") == "verifying":
            break
    assert queue.state.record("custom-checksum")["status"] == "verifying"
    queue.cancel("custom-checksum")
    blocker.result()
    gate.shutdown(wait=True)
    assert queue.state.record("custom-checksum")["status"] == "cancelled"


def test_mismatched_file_is_deleted_before_retry(tmp_path, clock, disk):
    app = _app(tmp_path, clock, disk, BAD)
    queue = app.state.queue
    queue.enqueue(["custom-checksum"], confirm_space=True)
    for _ in range(8):
        queue.tick()
        if queue.state.record("custom-checksum").get("checksum_status") == "retrying":
            break
    assert any("Removed" in line for line in queue.logs("custom-checksum"))


def test_state_writes_are_spaced_out(tmp_path, monkeypatch):
    store = StateStore(str(tmp_path))
    writes = []
    monkeypatch.setattr("app.state.atomic_write_json", lambda path, data: writes.append(path))
    store.save()
    assert store.save_if_due() is False
    store._last_save -= 5
    assert store.save_if_due() is True
    assert len(writes) == 2


def test_progress_ticks_do_not_rewrite_state(tmp_path, clock, disk, monkeypatch):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, fake_polls=1000))
    queue = app.state.queue
    item = next(row for row in app.state.catalog.items.values() if row["name"] == "AnyJev (serving code)")
    queue.enqueue([item["id"]])
    queue.tick()
    writes = []
    monkeypatch.setattr("app.state.atomic_write_json", lambda path, data: writes.append(path))
    for _ in range(20):
        queue.tick()
    assert len(writes) <= 1


def test_shutdown_flushes_state(tmp_path, clock, disk, monkeypatch):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk))
    writes = []
    monkeypatch.setattr("app.state.atomic_write_json", lambda path, data: writes.append(path))
    app.state.queue.shutdown()
    assert writes


def test_system_disk_caches_free_space(tmp_path, monkeypatch):
    probe = SystemDisk()
    calls = []
    monkeypatch.setattr(probe, "_measure", lambda path: calls.append(path) or 123)
    assert probe.free_bytes(str(tmp_path)) == 123
    assert probe.free_bytes(str(tmp_path)) == 123
    assert len(calls) == 1


def test_tree_listing_uses_the_pin_and_follows_pages(monkeypatch):
    urls = []

    def fetch(url, token=None):
        urls.append(url)
        return [{"type": "file", "path": "a.safetensors", "lfs": {"sha256": "x" * 64}}]

    item = {"src": "org/model", "method": "hf_snapshot", "pinned_revision": "c" * 40}
    _hf_files(item, fetch, None)
    assert f"/tree/{'c' * 40}?" in urls[0]
    assert tree_ref({"src": "o/m"}) == "main"
    assert _next_link('<https://huggingface.co/api/models/o/m/tree/main?cursor=abc>; rel="next"').endswith("cursor=abc")

    class FakeResponse:
        def __init__(self, body, link=None):
            self.body = body
            self.headers = {"Link": link} if link else {}

        def read(self, size=-1):
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    seen = []
    pages = iter(
        [
            FakeResponse(b'[{"path": "a"}]', '<https://huggingface.co/api/models/o/m/tree/main?cursor=2>; rel="next"'),
            FakeResponse(b'[{"path": "b"}]', '<https://evil.example/steal>; rel="next"'),
        ]
    )

    def fake_urlopen(request, timeout=30):
        seen.append((request.full_url, request.get_header("Authorization")))
        return next(pages)

    monkeypatch.setattr("app.checksums.urlopen", fake_urlopen)
    rows = default_fetch("https://huggingface.co/api/models/o/m/tree/main?recursive=1", "hf_secret")
    assert [row["path"] for row in rows] == ["a", "b"]
    assert len(seen) == 2
    assert all(header == "Bearer hf_secret" for _, header in seen)


def test_token_not_sent_to_lookalike_host(monkeypatch):
    captured = []

    class FakeResponse:
        headers = {}

        def read(self, size=-1):
            return b"{}"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr("app.checksums.urlopen", lambda request, timeout=30: captured.append(request.get_header("Authorization")) or FakeResponse())
    default_fetch("https://huggingface.co.evil.example/api/x", "hf_secret")
    assert captured == [None]


def test_existing_clone_fetches_before_checkout(tmp_path):
    dest = tmp_path / "repo"
    (dest / ".git").mkdir(parents=True)
    runner = RecordingRunner()
    spec = DownloadSpec(item_id="g", method="git", dest=str(dest), is_file=False, label="g", git_url="https://github.com/a/b.git", revision="d" * 40)
    handle = GitCheckoutHandle(spec, runner, {})
    assert git_args(runner.calls[0]["argv"])[3:5] == ["fetch", "--tags"]
    handle.poll()
    handle.poll()
    assert git_args(runner.calls[1]["argv"])[3:5] == ["checkout", "--detach"]
    assert Path(runner.calls[1]["argv"][-1]).name == "d" * 40
