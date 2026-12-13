"""Persistent queue state in ``_archive_state.json`` on the archive root."""

from __future__ import annotations

import threading
import time
from copy import deepcopy
from datetime import datetime, timezone

from app.config import DEFAULT_SETTINGS
from app.paths import join_path
from app.util import atomic_write_json, read_json


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class StateStore:
    def __init__(self, base_dir: str, started_ids: list[str] | None = None):
        self._lock = threading.RLock()
        self._last_save = 0.0
        self.base_dir = base_dir
        self.started_ids = list(started_ids or [])
        self.warning: str | None = None
        self.data = self._empty()
        self.load()

    def _path(self) -> str:
        return join_path(self.base_dir, "_archive_state.json")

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

    def set_base(self, base_dir: str) -> None:
        with self._lock:
            self.base_dir = base_dir
            self.load()

    def load(self) -> None:
        with self._lock:
            try:
                loaded = read_json_from_str_path(self._path())
            except OSError as exc:
                self.warning = f"Could not read archive state: {exc}"
                self.data = self._empty()
                return
            if not loaded:
                self.data = self._empty()
                self.warning = None
                self.save()
                return
            loaded.setdefault("items", {})
            loaded.setdefault("queue", [])
            loaded.setdefault("manual_checks", {})
            loaded.setdefault("presets", [])
            settings = dict(DEFAULT_SETTINGS)
            settings.update(loaded.get("settings") or {})
            loaded["settings"] = settings
            for record in loaded["items"].values():
                if record.get("status") in {"downloading", "verifying"}:
                    record["status"] = "queued"
                    record["error"] = record.get("error") or "Interrupted. It will resume."
            for item_id in self.started_ids:
                loaded["items"].setdefault(item_id, self._record(status="started"))
            self.data = loaded
            self.warning = None

    SAVE_INTERVAL = 2.0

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
            try:
                path = self._path()
                from pathlib import Path

                atomic_write_json(Path(path), self.data)
                self.warning = None
            except OSError as exc:
                self.warning = f"Could not write archive state: {exc}"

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
