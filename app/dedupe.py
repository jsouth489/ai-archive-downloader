"""Save space by hard-linking identical files inside the archive.

A scan groups files by size, then by SHA-256, and reports how much space linking would
save. Nothing changes during a scan. Applying the result checks each file's size and
digest again just before it is touched, makes the hard link under a temporary name and
then moves it over the duplicate, so a failure never leaves a file missing. Links are
only made on the same drive. Some network shares refuse hard links; those are reported
and skipped instead of stopping the run.

This module uses only the standard library, so the transfer tool can share its job helper.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

MIN_SIZE = 1024 * 1024
CHUNK = 4 * 1024 * 1024
MAX_ERRORS = 50
SKIP_DIRS = frozenset({".git", ".cache", "__pycache__"})
SKIP_SUFFIXES = (".mirror-partial", ".dedupe-partial", ".restore-partial", ".partial", ".partial.validator", ".tmp", ".incomplete")
MANIFEST_NAME = "ARCHIVE-MANIFEST.json"
REFUSED_ERRNOS = {errno.EPERM, errno.EACCES, errno.EXDEV, errno.EMLINK, getattr(errno, "ENOTSUP", 95), getattr(errno, "EOPNOTSUPP", 95)}


class JobBusy(Exception):
    pass


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def sha256_file(path: Path, cancel: threading.Event | None = None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            if cancel is not None and cancel.is_set():
                raise InterruptedError
            digest.update(chunk)
    return digest.hexdigest()


class BackgroundJob:
    """One job at a time, with a status snapshot, an error list and a cancel switch."""

    name = "archive-job"

    def __init__(self, data_dir: str | os.PathLike | None = None):
        self.data_dir = data_dir
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self.state: dict = {"status": "idle"}

    def status(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self.state))

    def running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def _set(self, **values) -> None:
        with self._lock:
            self.state.update(values)

    def _bump(self, key: str, amount: int = 1) -> None:
        with self._lock:
            self.state[key] = self.state.get(key, 0) + amount

    def _error(self, path: str, message: str) -> None:
        with self._lock:
            self.state["failed"] = self.state.get("failed", 0) + 1
            errors = self.state.setdefault("errors", [])
            if len(errors) < MAX_ERRORS:
                errors.append({"path": path, "message": message})

    def _launch(self, initial: dict, work, background: bool) -> dict:
        with self._lock:
            if self.running():
                raise JobBusy("This job is already running. Wait for it to finish or stop it.")
            self._cancel.clear()
            self.state = {"status": "running", "started_at": now_iso(), "failed": 0, "errors": [], "current": "", **initial}
            if background:
                self._thread = threading.Thread(target=self._guard, args=(work,), daemon=True, name=self.name)
                self._thread.start()
        if not background:
            self._guard(work)
        return self.status()

    def _guard(self, work) -> None:
        try:
            result = work() or {}
            status = result.pop("status", None) or ("done" if not self.status().get("failed") else "done_with_errors")
            self._set(status=status, finished_at=now_iso(), current="", **result)
        except InterruptedError:
            self._set(status="cancelled", finished_at=now_iso(), current="")
        except Exception as exc:  # noqa: BLE001 - any other error must not leave the job shown as running
            self._set(status="failed", finished_at=now_iso(), current="", message=str(exc) or type(exc).__name__)

    def cancel(self) -> dict:
        self._cancel.set()
        return self.status()

    def wait(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)


def _skip_name(name: str) -> bool:
    return name.endswith(SKIP_SUFFIXES) or name.endswith(".download-complete.json")


def _manifest_digests(base: Path) -> dict[str, tuple[int, str]]:
    """Digests from the exported manifest, used only for files not changed since it was written."""
    path = base / MANIFEST_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        for entry in item.get("files") or []:
            if not isinstance(entry, dict):
                continue
            rel = str(entry.get("path") or "").replace("\\", "/")
            digest = str(entry.get("sha256") or "").lower()
            try:
                size = int(entry.get("size") or 0)
            except (TypeError, ValueError):
                continue
            if rel and len(digest) == 64:
                out[rel] = (size, digest)
    return out


def _walk(base: Path, min_size: int):
    for current, dirs, files in os.walk(base):
        dirs[:] = sorted(name for name in dirs if name not in SKIP_DIRS)
        for name in sorted(files):
            if _skip_name(name):
                continue
            path = Path(current) / name
            try:
                info = path.lstat()
            except OSError:
                continue
            if not path.is_file() or path.is_symlink() or info.st_size < min_size:
                continue
            yield path, info


def scan(base_dir: str, *, min_size: int = MIN_SIZE, cancel: threading.Event | None = None, progress=None) -> dict:
    """Find groups of identical files. Changes nothing."""
    base = Path(base_dir)
    if not base.is_dir():
        raise ValueError("The archive folder was not found.")
    by_size: dict[int, list[tuple[Path, os.stat_result]]] = {}
    scanned = 0
    for path, info in _walk(base, min_size):
        if cancel is not None and cancel.is_set():
            raise InterruptedError
        by_size.setdefault(info.st_size, []).append((path, info))
        scanned += 1
    manifest = _manifest_digests(base)
    manifest_mtime = (base / MANIFEST_NAME).stat().st_mtime if manifest else 0.0
    groups = []
    hashed = 0
    reused = 0
    for size, rows in sorted(by_size.items(), reverse=True):
        inodes = {(info.st_dev, info.st_ino) for _path, info in rows}
        if len(inodes) < 2:
            continue
        by_digest: dict[str, list[tuple[Path, os.stat_result]]] = {}
        for path, info in rows:
            rel = path.relative_to(base).as_posix()
            if progress:
                progress(rel)
            known = manifest.get(rel)
            if known and known[0] == size and info.st_mtime <= manifest_mtime:
                digest = known[1]
                reused += 1
            else:
                digest = sha256_file(path, cancel)
                hashed += 1
            by_digest.setdefault(digest, []).append((path, info))
        for digest, same in by_digest.items():
            distinct = {(info.st_dev, info.st_ino) for _path, info in same}
            if len(distinct) < 2:
                continue
            per_device: dict[int, set[int]] = {}
            for _path, info in same:
                per_device.setdefault(info.st_dev, set()).add(info.st_ino)
            saving = sum((len(inos) - 1) * size for inos in per_device.values())
            groups.append(
                {
                    "sha256": digest,
                    "size": size,
                    "paths": [path.relative_to(base).as_posix() for path, _info in same],
                    "copies": len(distinct),
                    "bytes_saved": saving,
                }
            )
    total = sum(group["bytes_saved"] for group in groups)
    return {
        "files_scanned": scanned,
        "files_hashed": hashed,
        "digests_reused": reused,
        "groups": groups,
        "group_count": len(groups),
        "bytes_saved_possible": total,
        "min_size": min_size,
    }


def _inside(base: Path, rel: str) -> Path | None:
    pure = PurePosixPath(str(rel or "").replace("\\", "/"))
    if not rel or pure.is_absolute() or ".." in pure.parts or (pure.parts and ":" in pure.parts[0]):
        return None
    path = base.joinpath(*pure.parts)
    try:
        if not path.resolve().is_relative_to(base.resolve()):
            return None
    except OSError:
        return None
    return path


def apply(base_dir: str, groups: list[dict], *, cancel: threading.Event | None = None, on_error=None, progress=None) -> dict:
    """Replace duplicates with hard links to the first copy in each group."""
    base = Path(base_dir)
    linked = 0
    saved = 0
    skipped = 0
    refused: dict[int, str] = {}
    errors = 0

    def fail(rel: str, message: str) -> None:
        nonlocal errors
        errors += 1
        if on_error:
            on_error(rel, message)

    for group in groups or []:
        if cancel is not None and cancel.is_set():
            raise InterruptedError
        expected = str(group.get("sha256") or "").lower()
        paths = [str(rel) for rel in group.get("paths") or []]
        if len(paths) < 2 or len(expected) != 64:
            continue
        source = _inside(base, paths[0])
        if source is None or not source.is_file() or source.is_symlink():
            fail(paths[0], "The first copy is missing or outside the archive, so this group was skipped.")
            continue
        source_info = source.stat()
        if source_info.st_dev in refused:
            skipped += len(paths) - 1
            continue
        if source_info.st_size != int(group.get("size") or -1) or sha256_file(source, cancel) != expected:
            fail(paths[0], "The first copy changed since the scan, so this group was skipped. Scan again.")
            continue
        for rel in paths[1:]:
            if cancel is not None and cancel.is_set():
                raise InterruptedError
            if progress:
                progress(rel)
            target = _inside(base, rel)
            if target is None or not target.is_file() or target.is_symlink():
                fail(rel, "Missing, or outside the archive.")
                continue
            info = target.stat()
            if (info.st_dev, info.st_ino) == (source_info.st_dev, source_info.st_ino):
                skipped += 1
                continue
            if info.st_dev != source_info.st_dev:
                fail(rel, "On a different drive from the first copy, so it cannot be linked.")
                continue
            if source_info.st_dev in refused:
                skipped += 1
                continue
            if info.st_size != source_info.st_size or sha256_file(target, cancel) != expected:
                fail(rel, "This file changed since the scan, so it was left alone.")
                continue
            temp = target.with_name(target.name + ".dedupe-partial")
            try:
                temp.unlink(missing_ok=True)
                os.link(source, temp)
            except OSError as exc:
                if exc.errno in REFUSED_ERRNOS:
                    refused[source_info.st_dev] = str(target.parent)
                    skipped += 1
                    continue
                fail(rel, str(exc))
                continue
            try:
                os.replace(temp, target)
            except OSError as exc:
                temp.unlink(missing_ok=True)
                fail(rel, str(exc))
                continue
            linked += 1
            saved += info.st_size
    return {
        "linked": linked,
        "bytes_saved": saved,
        "skipped": skipped,
        "link_errors": errors,
        "refused": [
            {"folder": folder, "message": "This drive or share does not allow hard links, so its duplicates were left as copies."}
            for folder in refused.values()
        ],
    }


class DedupeJob(BackgroundJob):
    name = "archive-dedupe"

    def __init__(self, data_dir: str | os.PathLike | None = None):
        super().__init__(data_dir)
        self.last_scan: dict | None = None
        self.last_base: str | None = None

    def start_scan(self, base_dir: str, *, min_size: int = MIN_SIZE, background: bool = True) -> dict:
        def work() -> dict:
            result = scan(base_dir, min_size=min_size, cancel=self._cancel, progress=lambda rel: self._set(current=rel))
            self.last_scan = result
            self.last_base = base_dir
            return {"result": result}

        return self._launch({"mode": "scan", "dry_run": True}, work, background)

    def start_apply(self, base_dir: str, groups: list[dict] | None = None, *, background: bool = True) -> dict:
        if groups is None:
            if not self.last_scan or self.last_base != base_dir:
                raise ValueError("Scan for duplicates first, then apply the result.")
            groups = self.last_scan["groups"]
        chosen = list(groups)

        def work() -> dict:
            result = apply(base_dir, chosen, cancel=self._cancel, on_error=self._error, progress=lambda rel: self._set(current=rel))
            self.last_scan = None
            return {"result": result}

        return self._launch({"mode": "apply", "dry_run": False, "groups_total": len(chosen)}, work, background)
