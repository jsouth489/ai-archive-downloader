"""Copy the archive to a second drive, guided by the signed manifest.

Only files the manifest lists are copied. A file already on the mirror with the same
SHA-256 is skipped. Each copy goes to a temporary name, is read back and hashed, and
only then takes its real name, so a cut-off copy never looks complete. Nothing on the
mirror is ever deleted, and the manifest is refused if its signature does not match.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from app.manifest import MANIFEST_NAME, SUMS_NAME
from app.signing import ARCHIVE_PUB, SIG_NAME, verify_signature

EXTRA_FILES = (MANIFEST_NAME, SUMS_NAME, SIG_NAME, ARCHIVE_PUB, "custom_items.json", "_archive_state.json")
CHUNK = 4 * 1024 * 1024
MAX_ERRORS = 50


class MirrorError(Exception):
    pass


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def check_target(base_dir: str, target: str) -> Path:
    text = (target or "").strip()
    if not text:
        raise MirrorError("Choose a folder on the second drive.")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise MirrorError("Use a full folder path for the mirror.")
    base = Path(base_dir).resolve()
    resolved = path.resolve()
    if resolved == base or resolved.is_relative_to(base) or base.is_relative_to(resolved):
        raise MirrorError("The mirror folder cannot be inside the archive, or hold the archive.")
    return resolved


def safe_relative(rel: str) -> PurePosixPath | None:
    """A manifest path is used only when it stays inside the folder it names."""
    pure = PurePosixPath(str(rel or "").replace("\\", "/"))
    if not rel or pure.is_absolute() or ".." in pure.parts or (pure.parts and ":" in pure.parts[0]):
        return None
    return pure


def _sha256(path: Path, cancel: threading.Event | None = None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            if cancel is not None and cancel.is_set():
                raise InterruptedError
            digest.update(chunk)
    return digest.hexdigest()


class MirrorJob:
    def __init__(self, data_dir: str | os.PathLike | None = None):
        self.data_dir = data_dir
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self.state: dict = {"status": "idle"}

    def status(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self.state))

    def _set(self, **values) -> None:
        with self._lock:
            self.state.update(values)

    def _error(self, path: str, message: str) -> None:
        with self._lock:
            self.state["failed"] = self.state.get("failed", 0) + 1
            errors = self.state.setdefault("errors", [])
            if len(errors) < MAX_ERRORS:
                errors.append({"path": path, "message": message})

    def start(self, base_dir: str, target: str, *, background: bool = True, require_signed: bool = False) -> dict:
        destination = check_target(base_dir, target)
        base = Path(base_dir)
        manifest_path = base / MANIFEST_NAME
        if not manifest_path.is_file():
            raise MirrorError("Export the archive manifest first. The mirror copies what it lists.")
        signature = verify_signature(str(base), self.data_dir)
        if signature["status"] == "invalid":
            raise MirrorError("The manifest signature does not match, so the mirror was not started: " + signature.get("message", ""))
        if require_signed and signature["status"] != "valid":
            raise MirrorError("A scheduled mirror needs a manifest signed by this computer's key. Export the manifest to sign it.")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise MirrorError(f"The manifest could not be read: {exc}") from exc
        files = []
        for item in manifest.get("items") or []:
            for entry in (item or {}).get("files") or []:
                if isinstance(entry, dict):
                    files.append(entry)
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise MirrorError("A mirror copy is already running.")
            self._cancel.clear()
            self.state = {
                "status": "running",
                "target": str(destination),
                "started_at": _now(),
                "files_total": len(files),
                "files_done": 0,
                "bytes_total": sum(int(entry.get("size") or 0) for entry in files),
                "bytes_done": 0,
                "copied": 0,
                "skipped": 0,
                "failed": 0,
                "current": "",
                "errors": [],
                "signature": signature["status"],
            }
            if background:
                self._thread = threading.Thread(target=self._run, args=(base, destination, files), daemon=True, name="archive-mirror")
                self._thread.start()
        if not background:
            self._run(base, destination, files)
        return self.status()

    def cancel(self) -> dict:
        self._cancel.set()
        return self.status()

    def wait(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _run(self, base: Path, destination: Path, files: list[dict]) -> None:
        try:
            destination.mkdir(parents=True, exist_ok=True)
            for entry in files:
                if self._cancel.is_set():
                    self._set(status="cancelled", finished_at=_now(), current="")
                    return
                self._one(base, destination, entry)
            for name in EXTRA_FILES:
                source = base / name
                if source.is_file():
                    temp = destination / (name + ".mirror-partial")
                    shutil.copy2(source, temp)
                    os.replace(temp, destination / name)
            status = "done" if not self.status().get("failed") else "done_with_errors"
            self._set(status=status, finished_at=_now(), current="")
        except InterruptedError:
            self._set(status="cancelled", finished_at=_now(), current="")
        except OSError as exc:
            self._set(status="failed", finished_at=_now(), current="", message=str(exc))

    def _one(self, base: Path, destination: Path, entry: dict) -> None:
        rel = str(entry.get("path") or "")
        expected = str(entry.get("sha256") or "").lower()
        size = int(entry.get("size") or 0)
        pure = safe_relative(rel)
        self._set(current=rel)
        try:
            if pure is None:
                self._error(rel, "Skipped a path that leaves the archive folder.")
                return
            source = base.joinpath(*pure.parts)
            target = destination.joinpath(*pure.parts)
            if not target.resolve().is_relative_to(destination) or not source.resolve().is_relative_to(base.resolve()):
                self._error(rel, "Skipped a path that leaves the archive folder.")
                return
            if not source.is_file():
                self._error(rel, "Missing in the archive.")
                return
            if target.is_file() and target.stat().st_size == source.stat().st_size and expected and _sha256(target, self._cancel) == expected:
                with self._lock:
                    self.state["skipped"] += 1
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_name(target.name + ".mirror-partial")
            shutil.copy2(source, temp)
            actual = _sha256(temp, self._cancel)
            if expected and actual != expected:
                temp.unlink(missing_ok=True)
                self._error(rel, "The copy does not match the manifest checksum, so it was not kept.")
                return
            os.replace(temp, target)
            with self._lock:
                self.state["copied"] += 1
        except InterruptedError:
            raise
        except OSError as exc:
            self._error(rel, str(exc))
        finally:
            with self._lock:
                self.state["files_done"] += 1
                self.state["bytes_done"] += size
