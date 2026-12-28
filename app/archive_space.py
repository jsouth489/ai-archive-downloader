"""Cached, non-blocking measurement of how much space the archive folder uses.

The walk stays inside the archive root, counts regular files only, and never follows
symlinks. A background thread fills the cache so the UI can keep showing the last
complete total, or a partial count, while a scan is still running.
"""

from __future__ import annotations

import os
import stat
import threading
from pathlib import Path

PROGRESS_EVERY = 64


def measure_tree(base_dir: str, *, max_files: int | None = None, progress=None, should_stop=None) -> dict:
    """Bytes and files under the archive folder. measured is False when the walk stopped early."""
    root = Path(base_dir)
    empty = {"bytes": 0, "files": 0, "measured": True, "partial": False, "exists": False}
    try:
        if not root.exists():
            return empty
    except OSError:
        return {**empty, "measured": False, "partial": True}

    total = files = 0

    def snapshot(measured: bool) -> dict:
        return {
            "bytes": total,
            "files": files,
            "measured": measured,
            "partial": not measured,
            "exists": True,
        }

    def report(measured: bool) -> dict:
        payload = snapshot(measured)
        if progress:
            progress(payload)
        return payload

    try:
        if root.is_symlink():
            # Measure the chosen folder itself, but do not follow links found inside it.
            root = root.resolve()
        if root.is_file():
            info = root.lstat()
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
                files = 1
            return report(True)
        if not root.is_dir():
            return report(True)
        for current, dirs, names in os.walk(root, followlinks=False):
            dirs[:] = [name for name in dirs if not os.path.islink(os.path.join(current, name))]
            for name in names:
                if should_stop and should_stop():
                    return report(False)
                path = os.path.join(current, name)
                try:
                    info = os.lstat(path)
                except OSError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                total += info.st_size
                files += 1
                if progress and files % PROGRESS_EVERY == 0:
                    report(False)
                if max_files is not None and files >= max_files:
                    return report(False)
    except OSError:
        return report(False)
    return report(True)


class ArchiveSpaceMeter:
    """One archive-folder scan at a time, with a cached last complete result."""

    def __init__(self, measure=None) -> None:
        self.measure = measure or measure_tree
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._base_dir = ""
        self._cache: dict | None = None
        self._live: dict | None = None
        self._scanning = False

    def status(self, base_dir: str, *, start: bool = True) -> dict:
        with self._lock:
            self._ensure_base(base_dir)
            if start and not self._scanning and (self._cache is None or self._cache.get("base_dir") != base_dir):
                self._launch_locked(base_dir)
            return self._snapshot_locked(base_dir)

    def refresh(self, base_dir: str) -> dict:
        with self._lock:
            self._ensure_base(base_dir)
            if not self._scanning:
                self._launch_locked(base_dir)
            return self._snapshot_locked(base_dir)

    def wait(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def shutdown(self) -> None:
        self._stop.set()
        self.wait(2)

    def _ensure_base(self, base_dir: str) -> None:
        if self._base_dir and self._base_dir != base_dir:
            self._stop.set()
            self._cache = None
            self._live = None
            self._scanning = False
        self._base_dir = base_dir

    def _launch_locked(self, base_dir: str) -> None:
        self._stop = threading.Event()
        self._scanning = True
        self._live = None
        self._thread = threading.Thread(target=self._run, args=(base_dir, self._stop), daemon=True, name="archive-space")
        self._thread.start()

    def _run(self, base_dir: str, stop: threading.Event) -> None:
        def on_progress(payload: dict) -> None:
            with self._lock:
                if self._base_dir == base_dir:
                    self._live = dict(payload)

        try:
            result = self.measure(base_dir, progress=on_progress, should_stop=stop.is_set)
        except Exception:  # noqa: BLE001 - a failed walk must not leave the meter scanning forever
            result = {"bytes": 0, "files": 0, "measured": False, "partial": True, "exists": True}
        with self._lock:
            if self._base_dir != base_dir:
                return
            self._scanning = False
            self._live = None
            stored = {
                "bytes": int(result.get("bytes") or 0),
                "files": int(result.get("files") or 0),
                "measured": bool(result.get("measured")),
                "partial": bool(result.get("partial")) or not result.get("measured"),
                "exists": bool(result.get("exists")),
                "base_dir": base_dir,
            }
            if stored["measured"]:
                stored["partial"] = False
                self._cache = stored
            elif self._cache is None:
                self._cache = stored

    def _snapshot_locked(self, base_dir: str) -> dict:
        scanning = self._scanning
        live = self._live
        cache = self._cache if self._cache and self._cache.get("base_dir") == base_dir else None
        if scanning and live is not None:
            source = live
            cached = False
        elif cache is not None:
            source = cache
            cached = True
        else:
            source = {"bytes": 0, "files": 0, "measured": False, "partial": scanning, "exists": Path(base_dir).exists()}
            cached = False
        measured = bool(source.get("measured")) and not scanning
        partial = bool(source.get("partial")) or (scanning and live is not None) or (not measured and (scanning or source.get("bytes")))
        if scanning and live is None and cache is not None:
            partial = False
            measured = True
        return {
            "bytes": int(source.get("bytes") or 0),
            "files": int(source.get("files") or 0),
            "measured": measured,
            "scanning": scanning,
            "partial": bool(partial) and not measured,
            "cached": cached,
            "exists": bool(source.get("exists")),
            "base_dir": base_dir,
        }
