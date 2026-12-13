"""Open-source prep: no built-in personal folder, a chosen folder, and plain-http confirms."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import DEFAULT_BASE_DIR, ROOT, AppConfig
from app.downloaders import Control, DownloadSpec, Progress, download_http
from app.main import create_app
from app.queue_manager import SystemClock
from app.throttle import RateLimiter
from tests.conftest import AUTH, make_config

PERSONAL = ("GigaNAS", "jsouth489", "Joe South", "Joe ", "already started")


def test_no_personal_folder_or_name_ships_in_the_code():
    shipped = [ROOT / "app" / "config.py", ROOT / "data" / "catalog.json", ROOT / "static" / "index.html", ROOT / "README.md", ROOT / "pyproject.toml"]
    for path in shipped:
        text = path.read_text(encoding="utf-8")
        for word in PERSONAL:
            assert word not in text, f"{word} is still in {path.name}"
    assert "GigaNAS" not in DEFAULT_BASE_DIR
    assert (ROOT / "LICENSE").read_text(encoding="utf-8").startswith("MIT License")


def test_from_env_without_a_saved_folder_is_not_chosen(tmp_path, monkeypatch):
    monkeypatch.delenv("AI_ARCHIVE_BASE", raising=False)
    monkeypatch.setenv("AI_ARCHIVE_DATA_DIR", str(tmp_path / "data"))
    config = AppConfig.from_env()
    assert config.base_dir == DEFAULT_BASE_DIR
    assert config.base_dir_chosen is False
    monkeypatch.setenv("AI_ARCHIVE_BASE", str(tmp_path / "picked"))
    assert AppConfig.from_env().base_dir_chosen is True


def _unchosen_app(tmp_path, clock, disk):
    config = make_config(tmp_path, clock=clock, disk=disk, base_dir=tmp_path / "suggested")
    config.base_dir_chosen = False
    return create_app(config)


def test_nothing_downloads_or_is_written_until_a_folder_is_chosen(tmp_path, clock, disk):
    app = _unchosen_app(tmp_path, clock, disk)
    client = TestClient(app, headers=AUTH)
    assert client.get("/api/snapshot").json()["base_dir_chosen"] is False
    item_id = next(iter(app.state.catalog.items))
    app.state.queue.enqueue([item_id], confirm_space=True)
    for _ in range(5):
        app.state.queue.tick()
    assert app.state.state.record(item_id)["status"] == "queued"
    assert not (tmp_path / "suggested").exists()

    picked = tmp_path / "picked"
    response = client.post("/api/base-dir", json={"path": str(picked)})
    assert response.status_code == 200
    snap = client.get("/api/snapshot").json()
    assert snap["base_dir_chosen"] is True
    assert item_id in app.state.state.queue()
    assert (picked / "_archive_state.json").exists()
    app.state.queue.tick()
    assert app.state.state.record(item_id)["status"] in {"downloading", "verifying", "completed"}


def test_meta_text_shows_the_chosen_folder(client, tmp_path):
    meta = client.get("/api/meta").json()
    assert "{archive}" not in meta["folder_tree"]
    assert meta["folder_tree"].startswith(str(tmp_path / "nas"))
    assert str(tmp_path / "nas") in meta["setup"]


def _http_body(url):
    return {"name": "plain file", "suite": 10, "method": "http", "src": url, "download_url": url, "category": "custom", "new_pack_title": "Plain"}


def test_plain_http_needs_a_second_save(client):
    url = "http://example.com/file.bin"
    first = client.post("/api/custom", json=_http_body(url))
    assert first.status_code == 409
    assert first.json()["detail"]["plain_http"] is True
    second = client.post("/api/custom", json=dict(_http_body(url), confirm_plain_http=True))
    assert second.status_code == 200, second.text
    https = client.post("/api/custom", json=_http_body("https://example.com/other.bin"))
    assert https.status_code == 200, https.text


PAYLOAD = b"0123456789" * 3000


class RedirectHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/start":
            self.send_response(302)
            self.send_header("Location", "/real")
            self.end_headers()
            return
        header = self.headers.get("Range")
        if header:
            start = int(header.split("=")[1].split("-")[0])
            chunk = PAYLOAD[start:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(PAYLOAD) - 1}/{len(PAYLOAD)}")
        else:
            chunk = PAYLOAD
            self.send_response(200)
        self.send_header("Content-Length", str(len(chunk)))
        self.end_headers()
        self.wfile.write(chunk)

    def log_message(self, fmt, *args):
        return


def test_resume_survives_a_redirect(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        host, port = server.server_address[:2]
        dest = tmp_path / "file.bin"
        Path(str(dest) + ".partial").write_bytes(PAYLOAD[:7000])
        spec = DownloadSpec(item_id="r", method="http", dest=str(dest), is_file=True, label="r", url=f"http://{host}:{port}/start", bytes_total=len(PAYLOAD))
        progress = Progress()
        download_http(spec, RateLimiter(SystemClock()), Control(), progress)
        assert progress.finished is True
        assert dest.read_bytes() == PAYLOAD
        assert any("resuming at 7000" in line for line in progress.logs)
    finally:
        server.shutdown()
        server.server_close()
