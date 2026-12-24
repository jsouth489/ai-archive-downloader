"""Daily repo refresh at a local clock time, with catch-up after the app was closed.

When auto refresh is on, the app checks archived repos and downloads newer files once
per day at the configured HH:MM in local time. The last successful run is saved in the
data folder. If that time passed while the app was closed, the refresh runs as soon as
the app starts again, unless it already succeeded for that day's window.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from app.util import atomic_write_json, read_json

logger = logging.getLogger(__name__)

POLL_SECONDS = 30.0
STATE_NAME = "auto_refresh.json"
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
DEFAULT_TIME = "03:00"


def parse_hhmm(text: str | None) -> tuple[int, int]:
    match = TIME_RE.match(str(text or "").strip())
    if not match:
        raise ValueError("Daily refresh time must look like HH:MM in 24 hour local time.")
    return int(match.group(1)), int(match.group(2))


def clean_time(text: str | None) -> str:
    hour, minute = parse_hhmm(text or DEFAULT_TIME)
    return f"{hour:02d}:{minute:02d}"


def most_recent_slot(now: datetime, hour: int, minute: int) -> datetime:
    """The latest scheduled local time that has already arrived."""
    slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if now < slot:
        slot -= timedelta(days=1)
    return slot


class AutoRefresh:
    def __init__(self, refresh, state, data_dir: Path, clock=time.time, now_local=None):
        self.refresh = refresh
        self.state = state
        self.path = Path(data_dir) / STATE_NAME
        self.clock = clock
        self.now_local = now_local or datetime.now
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        stored = read_json(self.path) or {}
        self._status = {
            "last_success": float(stored.get("last_success") or 0),
            "last_attempt": float(stored.get("last_attempt") or 0),
            "last_result": str(stored.get("last_result") or ""),
            "last_error": str(stored.get("last_error") or ""),
            "last_slot": str(stored.get("last_slot") or ""),
        }

    def enabled(self) -> bool:
        return bool(self.state.settings().get("auto_refresh_enabled"))

    def daily_time(self) -> str:
        try:
            return clean_time(self.state.settings().get("auto_refresh_time") or DEFAULT_TIME)
        except ValueError:
            return DEFAULT_TIME

    def due(self, now: datetime | None = None) -> bool:
        if not self.enabled():
            return False
        now = now or self.now_local()
        hour, minute = parse_hhmm(self.daily_time())
        slot = most_recent_slot(now, hour, minute)
        last = self._status.get("last_success") or 0
        if not last:
            return True
        last_local = datetime.fromtimestamp(last)
        return last_local < slot

    def status(self) -> dict:
        now = self.now_local()
        hour, minute = parse_hhmm(self.daily_time())
        slot = most_recent_slot(now, hour, minute)
        next_slot = slot + timedelta(days=1) if now >= slot.replace() else slot
        if now >= slot and self._status.get("last_success") and datetime.fromtimestamp(self._status["last_success"]) >= slot:
            next_slot = slot + timedelta(days=1)
        elif now < slot:
            next_slot = slot
        return {
            "enabled": self.enabled(),
            "time": self.daily_time(),
            "due": self.due(now),
            "next_run_at": next_slot.replace(microsecond=0).isoformat(timespec="minutes"),
            "last_success_at": _iso_local(self._status.get("last_success")),
            "last_attempt_at": _iso_local(self._status.get("last_attempt")),
            "last_result": self._status.get("last_result") or "",
            "last_error": self._status.get("last_error") or "",
            "last_slot": self._status.get("last_slot") or "",
        }

    def run_once(self, *, reason: str = "manual") -> dict:
        with self._lock:
            now = self.now_local()
            hour, minute = parse_hhmm(self.daily_time())
            slot = most_recent_slot(now, hour, minute)
            self._status["last_attempt"] = self.clock()
            try:
                result = self.refresh.run_now(download=True, confirm_space=True)
                ok = result.get("status") in {"done", "done_with_errors"}
                message = result.get("message") or result.get("status") or ""
                if ok:
                    self._status.update(
                        last_success=self.clock(),
                        last_result=message,
                        last_error="",
                        last_slot=slot.replace(microsecond=0).isoformat(timespec="minutes"),
                    )
                else:
                    self._status.update(last_result=message, last_error=result.get("message") or "The refresh did not finish.")
            except Exception as exc:  # noqa: BLE001
                logger.exception("auto refresh failed")
                self._status.update(last_error=str(exc) or type(exc).__name__, last_result="The refresh did not finish.")
                result = {"status": "failed", "message": self._status["last_error"]}
            self._save()
            return {**self.status(), "reason": reason, "refresh": result}

    def tick(self) -> dict | None:
        if not self.due():
            return None
        if self.refresh.running():
            return None
        return self.run_once(reason="schedule")

    def start_background(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="archive-auto-refresh", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        try:
            self.tick()
        except Exception:  # noqa: BLE001
            logger.exception("auto refresh catch-up failed")
        while not self._stop.wait(POLL_SECONDS):
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                logger.exception("auto refresh loop failed")

    def _save(self) -> None:
        try:
            atomic_write_json(self.path, self._status)
        except OSError:
            logger.exception("could not save auto refresh status")


def _iso_local(stamp: float | None) -> str:
    if not stamp:
        return ""
    return datetime.fromtimestamp(stamp).replace(microsecond=0).isoformat(timespec="seconds")
