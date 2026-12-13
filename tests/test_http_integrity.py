"""Direct downloads finish only when every promised byte arrived, and resume only onto the same file."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app.downloaders import Control, DownloadSpec, Progress, download_http
from app.hashing import _skipped
from app.queue_manager import SystemClock
from app.throttle import RateLimiter

OLD = b"0123456789" * 3000
NEW = b"abcdefghij" * 3000


class Handler(BaseHTTPRequestHandler):
    mode = "normal"
    body = NEW
    etag = '"v2"'
    seen: list = []

    def do_GET(self):
        Handler.seen.append(dict(self.headers))
        data = Handler.body
        header = self.headers.get("Range")
        if_range = self.headers.get("If-Range")
        if header:
            start = int(header.split("=")[1].split("-")[0])
            if start >= len(data):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(data)}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if if_range is None or if_range == Handler.etag:
                chunk = data[start:]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
            else:
                chunk = data
                self.send_response(200)
        else:
            chunk = data
            self.send_response(200)
        self.send_header("ETag", Handler.etag)
        self.send_header("Content-Length", str(len(chunk)))
        self.end_headers()
        if Handler.mode == "short":
            self.wfile.write(chunk[: len(chunk) // 2])
            self.wfile.flush()
            self.close_connection = True
            return
        self.wfile.write(chunk)

    def log_message(self, fmt, *args):
        return


def _run(tmp_path, partial_bytes=None, validator=None):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    dest = tmp_path / "file.bin"
    partial = Path(str(dest) + ".partial")
    if partial_bytes is not None:
        partial.write_bytes(partial_bytes)
    if validator is not None:
        Path(str(partial) + ".validator").write_text(validator, encoding="utf-8")
    spec = DownloadSpec(item_id="h", method="http", dest=str(dest), is_file=True, label="file", url=f"http://{host}:{port}/file.bin")
    progress = Progress()
    try:
        download_http(spec, RateLimiter(SystemClock()), Control(), progress)
    finally:
        server.shutdown()
        server.server_close()
    return dest, partial, progress


def _reset(mode="normal", body=NEW, etag='"v2"'):
    Handler.mode, Handler.body, Handler.etag, Handler.seen = mode, body, etag, []


def test_a_cut_off_body_is_never_saved_under_the_final_name(tmp_path):
    _reset(mode="short")
    dest, partial, progress = _run(tmp_path)
    assert not dest.exists()
    assert progress.failed and progress.transient
    assert "ended early" in progress.error
    assert partial.stat().st_size == len(NEW) // 2


def test_the_retry_resumes_and_finishes_the_cut_off_file(tmp_path):
    _reset(mode="short")
    _run(tmp_path)
    _reset()
    dest, partial, progress = _run(tmp_path, validator=None)
    assert progress.finished
    assert dest.read_bytes() == NEW
    assert not partial.exists()
    assert not Path(str(partial) + ".validator").exists()
    assert Handler.seen[0].get("If-Range") == '"v2"'


def test_a_changed_upstream_file_starts_over_instead_of_stitching(tmp_path):
    _reset(etag='"v2"')
    dest, _, progress = _run(tmp_path, partial_bytes=OLD[:5000], validator='"v1"')
    assert progress.finished
    assert dest.read_bytes() == NEW


def test_a_partial_that_is_already_whole_finishes_on_416(tmp_path):
    _reset()
    dest, partial, progress = _run(tmp_path, partial_bytes=NEW)
    assert progress.finished
    assert dest.read_bytes() == NEW
    assert not partial.exists()


def test_a_partial_larger_than_the_server_file_is_removed(tmp_path):
    _reset()
    dest, partial, progress = _run(tmp_path, partial_bytes=NEW + b"extra")
    assert progress.failed and progress.transient
    assert not partial.exists() and not dest.exists()


def test_a_weak_etag_is_never_sent_as_if_range(tmp_path):
    _reset()
    _run(tmp_path, partial_bytes=NEW[:100], validator='W/"weak"')
    assert "If-Range" not in Handler.seen[0]


def test_validator_files_are_left_out_of_checksums(tmp_path):
    assert _skipped(tmp_path / "model.bin.partial.validator")
