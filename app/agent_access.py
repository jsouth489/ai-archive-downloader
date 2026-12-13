"""Lets a local AI agent queue downloads, only while the user has turned it on.

When the "Let AI agents queue downloads" setting is on, the app makes a separate
agent token and writes it, with the app's local address, to data/agent_token.json,
readable only by this user. The MCP server reads that file to call one endpoint,
POST /api/agent/queue. The agent token opens nothing else: every other API path still
needs the browser's launch token. Turning the setting off, or quitting the app,
deletes the file and the token.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import threading
from pathlib import Path

AGENT_TOKEN_FILE = "agent_token.json"  # noqa: S105 - a file name, not a secret
AGENT_PATH_PREFIX = "/api/agent/"
MAX_AGENT_ITEMS = 20


def local_url(host: str, port: int) -> str:
    if not host or host in {"0.0.0.0", "::"}:  # noqa: S104 - comparing, not binding
        host = "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}"


class AgentAccess:
    def __init__(self, data_dir: Path, url: str, settings_getter):
        self.path = Path(data_dir) / AGENT_TOKEN_FILE
        self.url = url
        self.settings_getter = settings_getter
        self._token: str | None = None
        self._lock = threading.Lock()

    @property
    def token(self) -> str | None:
        return self._token

    def enabled(self) -> bool:
        return bool((self.settings_getter() or {}).get("agent_queue_enabled"))

    def sync(self) -> None:
        """Create or remove the token file to match the setting."""
        with self._lock:
            if self.enabled():
                if not self._token or not self.path.is_file():
                    self._token = secrets.token_urlsafe(32)
                    self._write()
            else:
                self._clear()

    def close(self) -> None:
        with self._lock:
            self._clear()

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = os.open(self.path, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"url": self.url, "token": self._token}, handle)

    def _clear(self) -> None:
        self._token = None
        with contextlib.suppress(FileNotFoundError, OSError):
            self.path.unlink()
