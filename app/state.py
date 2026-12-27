"""Persistent queue state in ``_archive_state.json`` on the archive root."""

from __future__ import annotations

import os
import threading
import time
from copy import deepcopy
from datetime import UTC, datetime

from app.archive_lock import ArchiveLock
from app.config import DEFAULT_SETTINGS
from app.paths import join_path
from app.util import atomic_write_json, read_json

STATE_NAME = "_archive_state.json"


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


class StateStore:
    def __init__(self, base_dir: str, started_ids: list[str] | None = None, chosen: bool = True, lock_kind: str = "app"):
        self._lock = threading.RLock()
        # One writer per archive folder; see app/archive_lock.py.
        self.archive_lock = ArchiveLock(kind=lock_kind)
        self._blocked = False
        # True while the state file is there but could not be read. Nothing is written over it until it is read.
        self._unread = False
        # True when no state file was found and none has been written yet, such as an archive share that is not mounted.
        self._absent = False
        # False until the user picks a folder: state then lives in memory only.
        self.chosen = chosen
        self._last_save = 0.0
        self._last_backup = 0.0
        self.base_dir = base_dir
        self.started_ids = list(started_ids or [])
        self.warning: str | None = None
        self.data = self._empty()
        self.load()

    def _path(self) -> str:
        return join_path(self.base_dir, STATE_NAME)

    def _backup_path(self) -> str:
        return join_path(self.base_dir, STATE_NAME + ".bak")

    def _read_state(self) -> dict | None:
        """The state file, or its backup when the file is damaged. Raises OSError when neither can be read."""
        from pathlib import Path

        path = Path(self._path())
        try:
            loaded = read_json(path)
            self._absent = loaded is None
            if loaded is None or isinstance(loaded, dict):
                return loaded
            raise ValueError("the file does not hold a JSON object")
        except ValueError as exc:
            problem = str(exc)
        damaged = path.with_name(path.name + ".damaged")
        try:
            os.replace(path, damaged)
        except OSError:
            damaged = path
        backup = Path(self._backup_path())
        try:
            restored = read_json(backup)
        except (OSError, ValueError):
            restored = None
        if isinstance(restored, dict):
            self.warning = (
                f"The archive state file was damaged ({problem}), so its backup was used. "
                f"Downloads since that backup may show as not started. The damaged copy is kept as {damaged.name}."
            )
            return restored
        self.warning = (
            f"The archive state file was damaged ({problem}) and no backup could be read, so the queue starts empty. "
            f"Files already on disk are untouched, and the damaged copy is kept as {damaged.name}."
        )
        return None

    def _empty(self) -> dict:
        items = {}
        for item_id in self.started_ids:
            items[item_id] = self._record(status="started")
        return {
            "version": 1,
            "items": items,
            "queue": [],
            "settings": dict(DEFAULT_SETTINGS),
            "manual_checks": {},
            "presets": [],
            "overlap_dismissed": [],
            "updated_at": _now(),
        }

    @staticmethod
    def _record(**kwargs) -> dict:
        base = {
            "status": "not_started",
            "bytes_done": 0,
            "bytes_total": 0,
            "error": None,
            "attempts": 0,
            "auto_retry": False,
            "on_nas": False,
            "speed_bps": 0,
            "eta_seconds": None,
            "updated_at": _now(),
        }
        base.update(kwargs)
        return base

    @property
    def writable(self) -> bool:
        """False while another copy of the app or a sync holds this archive, or its state file cannot be read."""
        return not self.chosen or (self.archive_lock.held and not self._unread)

    def hold_reason(self) -> str:
        """Why nothing is written now, as the start of a sentence."""
        if self._unread and self.archive_lock.held:
            return "The archive's state file cannot be read right now"
        return "Another copy of the app holds this archive"

    def release_lock(self) -> None:
        with self._lock:
            self.archive_lock.release()

    def _take_lock(self) -> bool:
        held = self.archive_lock.acquire(self.base_dir)
        self._blocked = not held
        if not held:
            self.warning = self.archive_lock.message()
        return held

    def set_base(self, base_dir: str) -> None:
        with self._lock:
            pending = self.data if not self.chosen else None
            if self.chosen and base_dir != self.base_dir:
                self.archive_lock.release()
            self.base_dir = base_dir
            self.chosen = True
            self.load()
            if pending is not None:
                self._carry_over(pending)

    def _carry_over(self, pending: dict) -> None:
        """Keep what was queued or set before the first folder was chosen."""
        for item_id, record in pending.get("items", {}).items():
            current = self.data["items"].get(item_id) or {}
            if record.get("status") not in {"not_started", "started"} and current.get("status", "not_started") in {"not_started", "started"}:
                self.data["items"][item_id] = record
        for item_id in pending.get("queue", []):
            if item_id not in self.data["queue"]:
                self.data["queue"].append(item_id)
        self.save()

    READ_RETRY_SECONDS = (0.2, 0.6)

    def _read_state_with_retries(self, waits: tuple[float, ...]) -> dict | None:
        """A share often answers again within a second, so try a few times before giving up."""
        for wait in waits:
            try:
                return self._read_state()
            except OSError:
                time.sleep(wait)
        return self._read_state()

    def _read_again(self) -> None:
        """Try the state file again after a failed read. What was changed here meanwhile is kept."""
        mine = self.data
        self.load(waits=())
        if self._unread:
            self.data = mine
            return
        for key, value in mine.get("settings", {}).items():
            if key in DEFAULT_SETTINGS and value != DEFAULT_SETTINGS[key]:
                self.data["settings"][key] = value
        self.data["manual_checks"].update(mine.get("manual_checks") or {})
        names = {row.get("name") for row in mine.get("presets") or []}
        self.data["presets"] = [row for row in self.data["presets"] if row.get("name") not in names] + list(mine.get("presets") or [])
        self._carry_over(mine)

    def load(self, waits: tuple[float, ...] | None = None) -> None:
        with self._lock:
            self._unread = False
            self._absent = False
            if not self.chosen:
                self.data = self._empty()
                self.warning = None
                return
            self.warning = None
            self._take_lock()
            try:
                loaded = self._read_state_with_retries(self.READ_RETRY_SECONDS if waits is None else waits)
            except OSError as exc:
                # The saved queue is probably fine and only out of reach, so it must not be replaced.
                self._unread = True
                held = f"{self.warning} " if self.warning else ""
                self.warning = (
                    f"{held}Could not read archive state: {exc}. Nothing downloads and nothing is saved until it can be read. "
                    "The app keeps trying, and the saved queue is untouched."
                )
                self.data = self._empty()
                return
            if not loaded:
                self.data = self._empty()
                if self.archive_lock.held:
                    self.save()
                return
            loaded.setdefault("items", {})
            loaded.setdefault("queue", [])
            loaded.setdefault("manual_checks", {})
            loaded.setdefault("presets", [])
            loaded.setdefault("overlap_dismissed", [])
            settings = dict(DEFAULT_SETTINGS)
            settings.update(loaded.get("settings") or {})
            loaded["settings"] = settings
            for record in loaded["items"].values():
                if record.get("status") == "verifying":
                    # The transfer had finished. Only the check runs again, never a new download.
                    record["resume_check"] = True
                    record["error"] = "Interrupted while checking. The check will run again."
                elif record.get("status") == "downloading":
                    # The queue looks for a completion marker before it downloads again.
                    record["status"] = "queued"
                    record["interrupted_download"] = True
                    record["error"] = record.get("error") or "Interrupted. It will resume."
            for item_id in self.started_ids:
                loaded["items"].setdefault(item_id, self._record(status="started"))
            self.data = loaded

    SAVE_INTERVAL = 2.0
    BACKUP_INTERVAL = 600.0

    def save_if_due(self, interval: float | None = None) -> bool:
        """Write the state file at most every few seconds. Progress ticks use this."""
        wait = self.SAVE_INTERVAL if interval is None else interval
        if time.monotonic() - self._last_save < wait:
            return False
        self.save()
        return True

    def save(self) -> None:
        with self._lock:
            self._last_save = time.monotonic()
            self.data["updated_at"] = _now()
            if not self.chosen:
                return
            was_blocked = self._blocked
            if not self.archive_lock.heartbeat():
                self._blocked = True
                self.warning = self.archive_lock.message()
                return
            self._blocked = False
            if self._unread or (self._absent and os.path.exists(self._path())):
                # The file was out of reach before. Read it first, so the saved queue is never replaced by an empty one.
                self._read_again()
                return
            if was_blocked:
                # The other copy stopped. Its writes are on disk, so read them before writing ours.
                self.load()
                return
            try:
                path = self._path()
                from pathlib import Path

                self._rotate_backup(Path(path))
                atomic_write_json(Path(path), self.data)
                self._absent = False
                if self.warning and self.warning.startswith("Could not write archive state"):
                    self.warning = None
            except OSError as exc:
                self.warning = f"Could not write archive state: {exc}"

    def _rotate_backup(self, path) -> None:
        """Copy the last good state file to .bak, at most every BACKUP_INTERVAL seconds."""
        import shutil

        now = time.monotonic()
        if self._last_backup and now - self._last_backup < self.BACKUP_INTERVAL:
            return
        if not path.is_file():
            return
        try:
            loaded = read_json(path)
        except (OSError, ValueError):
            return  # never copy a damaged file over the good backup
        if not isinstance(loaded, dict):
            return
        try:
            shutil.copyfile(path, self._backup_path())
            self._last_backup = now
        except OSError:
            pass

    def snapshot(self) -> dict:
        with self._lock:
            return deepcopy(self.data)

    def settings(self) -> dict:
        with self._lock:
            return dict(self.data["settings"])

    def update_settings(self, values: dict) -> dict:
        with self._lock:
            current = self.data["settings"]
            for key, value in values.items():
                if key in DEFAULT_SETTINGS and value is not None:
                    current[key] = value
            self.save()
            return dict(current)

    def record(self, item_id: str) -> dict:
        with self._lock:
            items = self.data["items"]
            if item_id not in items:
                items[item_id] = self._record()
            return items[item_id]

    def update_record(self, item_id: str, **kwargs) -> dict:
        with self._lock:
            rec = self.record(item_id)
            rec.update(kwargs)
            rec["updated_at"] = _now()
            return rec

    def queue(self) -> list[str]:
        with self._lock:
            return list(self.data["queue"])

    def set_queue(self, item_ids: list[str]) -> None:
        with self._lock:
            self.data["queue"] = list(item_ids)

    def set_manual(self, item_id: str, checked: bool) -> None:
        with self._lock:
            if checked:
                self.data["manual_checks"][item_id] = True
            else:
                self.data["manual_checks"].pop(item_id, None)
            self.save()

    def presets(self) -> list[dict]:
        with self._lock:
            return deepcopy(self.data["presets"])

    def overlap_dismissed(self) -> list[str]:
        with self._lock:
            return list(self.data.get("overlap_dismissed") or [])

    def set_overlap_dismissed(self, pairs: list[str]) -> None:
        with self._lock:
            clean = sorted({str(pair) for pair in pairs if isinstance(pair, str) and pair.count("|") == 1 and len(pair) < 400})
            self.data["overlap_dismissed"] = clean[:5000]
            self.save()

    def delete_record(self, item_id: str) -> None:
        with self._lock:
            self.data["items"].pop(item_id, None)

    def save_preset(self, name: str, item_ids: list[str]) -> dict:
        with self._lock:
            presets = [row for row in self.data["presets"] if row.get("name") != name]
            row = {"name": name, "item_ids": list(item_ids)}
            presets.append(row)
            self.data["presets"] = presets
            self.save()
            return row


def read_json_from_str_path(path: str) -> dict | None:
    from pathlib import Path

    return read_json(Path(path))
