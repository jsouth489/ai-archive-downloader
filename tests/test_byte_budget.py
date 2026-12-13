"""One speed cap shared across direct downloads, and a preflight that keeps the reserve."""

from pathlib import Path

from app.downloaders import DownloadSpec, Progress, RealDownloader, retry_after_seconds
from app.main import create_app
from app.throttle import RateLimiter
from tests.conftest import make_config

GB = 1_000_000_000


class LiveProc:
    logs: list = []

    def running(self):
        return True

    def returncode(self):
        return None

    def stop(self):
        return None


class LiveRunner:
    def __init__(self):
        self.calls = []

    def start(self, argv, env, cwd=None):
        self.calls.append(argv)
        return LiveProc()


class Clock:
    def monotonic(self):
        return 0.0


def _http(tmp_path, name):
    return DownloadSpec(item_id=name, method="http", dest=str(tmp_path / name), is_file=True, label=name, url=f"https://github.com/a/{name}", http_engine="curl")


def _rate(argv):
    return argv[argv.index("--limit-rate") + 1]


def test_two_curl_downloads_split_the_cap(tmp_path):
    limiter = RateLimiter(Clock())
    limiter.configure(True, 10.0)
    runner = LiveRunner()
    downloader = RealDownloader(runner)
    downloader.start(_http(tmp_path, "a"), limiter, None)
    downloader.start(_http(tmp_path, "b"), limiter, None)
    full = f"{int(10_000_000 / 1024)}K"
    half = f"{int(5_000_000 / 1024)}K"
    assert _rate(runner.calls[0]) == full
    assert _rate(runner.calls[1]) == half


def test_no_cap_means_no_limit_flag(tmp_path):
    limiter = RateLimiter(Clock())
    runner = LiveRunner()
    RealDownloader(runner).start(_http(tmp_path, "a"), limiter, None)
    assert "--limit-rate" not in runner.calls[0]


def test_retry_after_parsing():
    assert retry_after_seconds("120") == 120
    assert retry_after_seconds("99999") == 3600
    assert retry_after_seconds(None) == 0
    assert retry_after_seconds("not a date") == 0


def _preflight(tmp_path, clock, disk, free, reserve_gb):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, settings={"min_free_gb": reserve_gb}))
    item = {"id": "custom-big", "name": "Big", "suite": 10, "tier": "opt", "category": "custom", "method": "http", "src": "https://github.com/a/b/releases/download/v1/big.bin", "download_url": "https://github.com/a/b/releases/download/v1/big.bin", "relpath": "10-glue/custom/big.bin", "size_bytes_est": 10 * GB, "license": "MIT", "custom": True}
    app.state.custom.add_item(item)
    disk.free = free
    return app


def test_preflight_keeps_the_reserve(tmp_path, clock, disk):
    app = _preflight(tmp_path, clock, disk, 25 * GB, 20)
    result = app.state.queue.preflight(["custom-big"])
    assert result["ok"] is False and result["reserve_bytes"] == 20 * GB
    assert "reserve" in result["message"]


def test_partial_bytes_reduce_the_need(tmp_path, clock, disk):
    app = _preflight(tmp_path, clock, disk, 25 * GB, 20)
    partial = Path(app.state.state.base_dir) / "10-glue/custom/big.bin.partial"
    partial.parent.mkdir(parents=True)
    with partial.open("wb") as handle:
        handle.truncate(6 * GB)
    result = app.state.queue.preflight(["custom-big"])
    assert result["already_bytes"] == 6 * GB and result["need_bytes"] == 4 * GB
    assert result["ok"] is True


def test_429_waits_at_least_retry_after(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, settings={"max_retries": 3, "retry_base_seconds": 1, "retry_cap_seconds": 2}))
    queue = app.state.queue

    class Handle:
        spec = None

        def poll(self):
            return Progress(failed=True, transient=True, error="HTTP 429", retry_after=600.0)

    item_id = next(iter(app.state.catalog.items))
    queue.state.update_record(item_id, status="downloading", attempts=1)
    queue._handles[item_id] = Handle()
    queue._poll()
    record = queue.state.record(item_id)
    assert record["auto_retry"] is True
    assert record["next_retry_at"] >= clock.monotonic() + 600 - 1
