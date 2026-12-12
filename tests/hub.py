"""Local stand-in for the Hugging Face and GitHub metadata APIs."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


MODEL = {
    "id": "acme/demo-gguf",
    "gated": "manual",
    "pipeline_tag": "text-generation",
    "cardData": {"license": "apache-2.0", "pretty_name": "Demo GGUF"},
    "usedStorage": 5_000_000_000,
    "tags": ["license:apache-2.0"],
}

TREE = [
    {"type": "file", "path": "model-Q4_K_M.gguf", "size": 4_000_000_000},
    {"type": "file", "path": "model-Q8_0.gguf", "size": 8_000_000_000},
    {"type": "file", "path": "README.md", "size": 1200},
]

GITHUB = {
    "name": "tool",
    "full_name": "acme/tool",
    "description": "A small tool",
    "size": 2048,
    "license": {"spdx_id": "MIT"},
    "html_url": "https://github.com/acme/tool",
}

FILE_BYTES = b"hello-archive" * 1000


class HubHandler(BaseHTTPRequestHandler):
    seen_auth: list[str] = []

    def do_HEAD(self):
        self._serve(head=True)

    def do_GET(self):
        self._serve(head=False)

    def log_message(self, fmt, *args):
        return

    def _serve(self, head: bool) -> None:
        auth = self.headers.get("Authorization")
        if auth:
            HubHandler.seen_auth.append(auth)
        path = self.path.split("?", 1)[0]
        if path == "/api/models/acme/demo-gguf":
            self._json(MODEL, head)
            return
        if path == "/api/models/acme/demo-gguf/tree/main":
            self._json(TREE, head)
            return
        if path == "/api/models/missing/nope":
            self.send_response(404)
            self.end_headers()
            return
        if path == "/repos/acme/tool":
            self._json(GITHUB, head)
            return
        if path == "/files/demo.bin":
            self._file(head)
            return
        self.send_response(404)
        self.end_headers()

    def _json(self, payload, head: bool) -> None:
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def _file(self, head: bool) -> None:
        data = FILE_BYTES
        start = 0
        status = 200
        chunk = data
        header = self.headers.get("Range")
        if header and header.startswith("bytes="):
            start = int(header.split("=")[1].split("-")[0] or 0)
            chunk = data[start:]
            status = 206
        self.send_response(status)
        self.send_header("Content-Length", str(len(chunk)))
        self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        if not head:
            self.wfile.write(chunk)


class Hub:
    def __init__(self) -> None:
        HubHandler.seen_auth = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), HubHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def seen_auth(self) -> list[str]:
        return HubHandler.seen_auth

    @property
    def origin(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
