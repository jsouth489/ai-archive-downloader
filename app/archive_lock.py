"""One writer per archive: a lock file on the archive root.

The app, the tray app and ``offline-ai-archive sync`` all write ``_archive_state.json`` and
append to ``.partial`` files. Two of them on one archive, on one computer or on two computers
that share a NAS folder, would overwrite each other's state and corrupt each other's downloads.
The first one to open the archive writes ``_archive_lock.json`` with its computer name, process
id and a heartbeat it renews while it runs. Any other copy sees a live lock and stays read-only
until that one stops. A lock whose heartbeat is old, or whose process is gone on this same
computer, is stale and is taken over.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

LOCK_NAME = "_archive_lock.json"
HEARTBEAT_SECONDS = 30.0
STALE_SECONDS = 300.0


def _now_text() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _age_seconds(text: str) -> float:
    try:
        when = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return float("inf")
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return (datetime.now(UTC) - when).total_seconds()


def pid_alive(pid: int) -> bool:
    """True when a process with this id runs on this computer. Never signals or stops it."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        process_query_limited_information = 0x1000
        still_active = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)  # signal 0 checks for the process and sends nothing
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


class ArchiveLock:
    def __init__(self, kind: str = "app", host: str | None = None, pid: int | None = None, alive=pid_alive):
        self.kind = kind
        self.host = host or socket.gethostname()
        self.pid = os.getpid() if pid is None else pid
        self.owner = uuid.uuid4().hex
        self.alive = alive
        self.base_dir: str | None = None
        self.held = False
        self.other: dict | None = None
        self._last_beat = 0.0

    def _path(self) -> Path:
        from app.paths import join_path

        return Path(join_path(self.base_dir or "", LOCK_NAME))

    def _read(self) -> dict | None:
        try:
            data = json.loads(self._path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _write(self) -> None:
        path = self._path()
        record = {
            "owner": self.owner,
            "kind": self.kind,
            "host": self.host,
            "pid": self.pid,
            "heartbeat": _now_text(),
        }
        tmp = path.with_name(f"{path.name}.{self.owner}.tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(record, indent=2) + "\n")
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp, path)

    def _usable(self, info: dict | None) -> bool:
        """True when this copy may take the archive: no lock, our own, or a stale one."""
        if not info:
            return True
        if info.get("owner") == self.owner:
            return True
        same_host = str(info.get("host") or "").lower() == self.host.lower()
        try:
            pid = int(info.get("pid") or 0)
        except (TypeError, ValueError):
            pid = 0
        if same_host and pid == self.pid:
            return True  # an earlier start of this same process, such as an app made again in one run
        if same_host and not self.alive(pid):
            return True
        return _age_seconds(str(info.get("heartbeat") or "")) > STALE_SECONDS

    def acquire(self, base_dir: str) -> bool:
        """Take the archive if no other live copy holds it. Safe to call again."""
        self.base_dir = base_dir
        info = self._read()
        if not self._usable(info):
            self.held = False
            self.other = info
            return False
        try:
            self._write()
        except OSError:
            # A read-only or missing folder: the state store reports that itself.
            self.held = True
            self.other = None
            return True
        check = self._read()
        if check and check.get("owner") != self.owner:
            self.held = False  # another copy wrote at the same moment and won
            self.other = check
            return False
        self.held = True
        self.other = None
        self._last_beat = time.monotonic()
        return True

    def heartbeat(self) -> bool:
        """Renew the lock every HEARTBEAT_SECONDS. False when another copy took it over."""
        if not self.base_dir:
            return self.held
        if self.held and time.monotonic() - self._last_beat < HEARTBEAT_SECONDS:
            return True
        return self.acquire(self.base_dir)

    def release(self) -> None:
        if not self.held or not self.base_dir:
            return
        info = self._read()
        if info and info.get("owner") == self.owner:
            try:
                self._path().unlink()
            except OSError:
                pass
        self.held = False

    def message(self) -> str:
        info = self.other or {}
        kind = "a nightly sync" if info.get("kind") == "sync" else "another copy of the app"
        host = info.get("host") or "another computer"
        return (
            f"This archive is in use by {kind} on {host}, so this copy will not download or save changes "
            "until that one stops. Close the other copy, or wait for the sync to finish."
        )

    def status(self) -> dict:
        return {"held_by_other": bool(self.base_dir) and not self.held, "message": "" if self.held else self.message()}
