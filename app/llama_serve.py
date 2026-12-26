"""Start and stop a local llama-server for one archived GGUF.

The server binds 127.0.0.1 on a free port, is health-checked, and is stopped cleanly
when the user asks or the app shuts down. Nothing is downloaded. The process is never
started unless llama-server is already on PATH.
"""

from __future__ import annotations

import logging
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from app.runtimes import HandoffError, Runtimes, command_text

logger = logging.getLogger(__name__)

HOST = "127.0.0.1"
PORT_START = 8080
PORT_END = 8099
HEALTH_TIMEOUT = 30.0
STOP_WAIT = 8.0


class ServeError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def find_free_port(start: int = PORT_START, end: int = PORT_END, host: str = HOST) -> int:
    for port in range(start, end + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
            except OSError:
                continue
            return port
    raise ServeError(f"No free local port between {start} and {end}.")


def default_health(url: str, timeout: float = 2.0) -> bool:
    try:
        with urlopen(url, timeout=timeout) as response:  # noqa: S310  # nosec B310 - loopback only
            return 200 <= int(getattr(response, "status", 200)) < 500
    except (URLError, OSError, ValueError):
        return False


class LlamaServe:
    def __init__(
        self,
        runtimes: Runtimes,
        *,
        which=None,
        popen=None,
        health=None,
        clock=time.time,
        sleep=time.sleep,
    ):
        self.runtimes = runtimes
        self.which = which or shutil.which
        self.popen = popen or subprocess.Popen
        self.health = health or default_health
        self.clock = clock
        self.sleep = sleep
        self._lock = threading.Lock()
        self._proc = None
        self._info: dict = {"status": "stopped"}

    def binary(self) -> str | None:
        return self.which("llama-server") or self.which("llama-server.exe")

    def status(self) -> dict:
        with self._lock:
            self._reap()
            return dict(self._info)

    def start(self, item: dict, file: str) -> dict:
        binary = self.binary()
        if not binary:
            raise ServeError("llama-server was not found on this computer. Install llama.cpp, then try again.")
        try:
            path, row = self.runtimes._locate(item, file)
        except HandoffError as exc:
            raise ServeError(exc.message) from exc
        projector = None
        if row.get("projectors"):
            try:
                from app.paths import resolve_under

                projector = Path(resolve_under(row["folder"], row["projectors"][0]))
            except ValueError:
                projector = None
        with self._lock:
            self._reap()
            if self._proc is not None:
                raise ServeError("A model is already running. Stop it first.")
            port = find_free_port()
            argv = [binary, "-m", str(path), "--host", HOST, "--port", str(port)]
            if projector and projector.is_file():
                argv += ["--mmproj", str(projector)]
            try:
                proc = self.popen(  # noqa: S603
                    argv,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                )
            except OSError as exc:
                raise ServeError(f"llama-server could not start: {exc}") from exc
            url = f"http://{HOST}:{port}"
            self._proc = proc
            self._info = {
                "status": "starting",
                "item_id": item.get("id"),
                "file": file,
                "port": port,
                "url": url,
                "pid": getattr(proc, "pid", None),
                "command": command_text(argv),
                "message": "Starting llama-server...",
            }
        healthy = self._wait_healthy(url)
        with self._lock:
            if self._proc is None:
                raise ServeError("llama-server stopped before it became ready.")
            if not healthy:
                self._stop_locked()
                raise ServeError("llama-server started but did not answer its health check.")
            self._info.update(status="running", message=f"Serving {file} at {url}.")
            return dict(self._info)

    def stop(self) -> dict:
        with self._lock:
            self._stop_locked()
            return dict(self._info)

    def shutdown(self) -> None:
        self.stop()

    def _wait_healthy(self, url: str) -> bool:
        deadline = self.clock() + HEALTH_TIMEOUT
        health_url = url.rstrip("/") + "/health"
        while self.clock() < deadline:
            proc = self._proc
            if proc is not None and proc.poll() is not None:
                return False
            if self.health(health_url) or self.health(url):
                return True
            self.sleep(0.2)
        return False

    def _reap(self) -> None:
        proc = self._proc
        if proc is None:
            return
        code = proc.poll()
        if code is None:
            return
        self._proc = None
        self._info = {
            "status": "stopped",
            "message": f"llama-server exited with code {code}.",
            "exit_code": code,
        }

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            self._info = {"status": "stopped", "message": "No model is running."}
            return
        try:
            proc.terminate()
        except OSError:
            pass
        deadline = time.time() + STOP_WAIT
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            time.sleep(0.1)
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=2)
            except Exception:  # noqa: BLE001
                logger.exception("llama-server did not exit after kill")
        self._info = {"status": "stopped", "message": "Stopped llama-server."}
