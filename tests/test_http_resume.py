import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app.downloaders import Control, DownloadSpec, PythonHttpHandle, RateLimiter, download_http
from app.downloaders import Progress
from app.queue_manager import SystemClock
from app.throttle import RateLimiter as Limiter


PAYLOAD = b"abcdefghijklmnopqrstuvwxyz" * 4000


class RangeHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        data = PAYLOAD
        header = self.headers.get("Range")
        if header:
            start = int(header.split("=")[1].split("-")[0])
            chunk = data[start:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        else:
            chunk = data
            self.send_response(200)
        self.send_header("Content-Length", str(len(chunk)))
        self.end_headers()
        self.wfile.write(chunk)

    def log_message(self, fmt, *args):
        return


def _server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    return server, f"http://{host}:{port}/payload.bin"


def test_http_download_resumes_from_partial(tmp_path):
    server, url = _server()
    try:
        dest = tmp_path / "payload.bin"
        partial = Path(str(dest) + ".partial")
        partial.write_bytes(PAYLOAD[:5000])
        spec = DownloadSpec(item_id="http-1", method="http", dest=str(dest), is_file=True, label="payload", url=url, bytes_total=len(PAYLOAD))
        limiter = Limiter(SystemClock())
        progress = Progress()
        download_http(spec, limiter, Control(), progress)
        assert progress.finished is True
        assert dest.read_bytes() == PAYLOAD
        assert not partial.exists()
    finally:
        server.shutdown()
        server.server_close()


def test_queue_runs_real_http_download(tmp_path, clock, disk):
    from app.downloaders import RealDownloader
    from app.main import create_app
    from tests.conftest import make_config

    server, url = _server()
    try:
        app = create_app(make_config(tmp_path, clock=clock, disk=disk, downloader=RealDownloader(), fake_downloads=False))
        created = app.state.custom.add_item(
            {
                "id": "custom-http-test",
                "name": "payload",
                "suite": 10,
                "tier": "opt",
                "kind": "web",
                "method": "http",
                "src": url,
                "license": "Unknown",
                "gb": len(PAYLOAD) / 1_000_000_000,
                "size_bytes_est": len(PAYLOAD),
                "note": "test",
                "include": [],
                "exclude": [],
                "relpath": "10-glue/custom/payload/payload.bin",
                "download_url": url,
                "started": False,
                "estimated": False,
                "gated": False,
                "custom": True,
                "packages": [],
                "docker_image": None,
            }
        )
        queue = app.state.queue
        queue.enqueue([created["id"]], confirm_space=True)
        for _ in range(40):
            queue.tick()
            if queue.state.record(created["id"])["status"] == "completed":
                break
            time.sleep(0.05)
        assert queue.state.record(created["id"])["status"] == "completed"
        target = Path(queue.state.base_dir) / "10-glue" / "custom" / "payload" / "payload.bin"
        # UNC vs local: base is a normal temp path, join uses os.path.join.
        from app.paths import join_path

        target = Path(join_path(queue.state.base_dir, "10-glue/custom/payload/payload.bin"))
        assert target.read_bytes() == PAYLOAD
    finally:
        server.shutdown()
        server.server_close()
