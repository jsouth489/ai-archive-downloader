"""Daily repo refresh at a local clock time, with catch-up after the app was closed.

When auto refresh is on, the app checks archived repos and downloads newer files once
per day at the configured HH:MM in local time. The last successful run is saved in the
data folder. If that time passed while the app was closed, the refresh runs as soon as
the app starts again, unless it already succeeded for that day's window.

When a run fails, for example because the computer is offline, the next try waits: five
minutes at first, then twice as long after each failure, up to four hours. A run the user
stops counts as done for that day.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from app.dedupe import JobBusy
from app.util import atomic_write_json, read_json

logger = logging.getLogger(__name__)

POLL_SECONDS = 30.0
RETRY_FIRST = timedelta(minutes=5)
RETRY_LONGEST = timedelta(hours=4)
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
    def __init__(self, refresh, state, data_dir: Path, clock=time.time, now_local=None, catalog_check=None, catalog_status=None):
        self.refresh = refresh
        self.state = state
        self.path = Path(data_dir) / STATE_NAME
        self.clock = clock
        self.now_local = now_local or datetime.now
        self.catalog_check = catalog_check
        self.catalog_status = catalog_status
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
            "last_stopped": float(stored.get("last_stopped") or 0),
            "failures": int(stored.get("failures") or 0),
            "catalog_checked_at": str(stored.get("catalog_checked_at") or ""),
            "catalog_error": str(stored.get("catalog_error") or ""),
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
        if self._settled(slot):
            return False
        retry_at = self.retry_at()
        return retry_at is None or now >= retry_at or now < retry_at - RETRY_LONGEST

    def _settled(self, slot: datetime) -> bool:
        """True when the run for this slot finished, or the user stopped it."""
        last = max(self._status.get("last_success") or 0, self._status.get("last_stopped") or 0)
        return bool(last) and datetime.fromtimestamp(last) >= slot

    def retry_at(self) -> datetime | None:
        """When a failed run may be tried again, or None when the last run did not fail."""
        failures = self._status.get("failures") or 0
        if not failures or not self._status.get("last_attempt"):
            return None
        wait = min(RETRY_FIRST * 2 ** min(failures - 1, 10), RETRY_LONGEST)
        return datetime.fromtimestamp(self._status["last_attempt"]) + wait

    def status(self) -> dict:
        now = self.now_local()
        hour, minute = parse_hhmm(self.daily_time())
        slot = most_recent_slot(now, hour, minute)
        retry_at = self.retry_at()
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
            "retry_at": _iso_local(retry_at.timestamp()) if retry_at and not self._settled(slot) else "",
            "last_success_at": _iso_local(self._status.get("last_success")),
            "last_attempt_at": _iso_local(self._status.get("last_attempt")),
            "last_result": self._status.get("last_result") or "",
            "last_error": self._status.get("last_error") or "",
            "last_slot": self._status.get("last_slot") or "",
            "catalog_checked_at": self._catalog_checked_at(),
            "catalog_error": self._status.get("catalog_error") or "",
        }

    def _catalog_checked_at(self) -> str:
        stored = str(self._status.get("catalog_checked_at") or "")
        if stored:
            return stored
        if self.catalog_status:
            try:
                return str((self.catalog_status() or {}).get("checked_at") or "")
            except Exception:  # noqa: BLE001
                return ""
        return ""

    def _check_catalog(self) -> dict:
        if not self.catalog_check:
            return {}
        try:
            result = self.catalog_check() or {}
            checked_at = str(result.get("checked_at") or "")
            if not checked_at and self.catalog_status:
                checked_at = str((self.catalog_status() or {}).get("checked_at") or "")
            self._status["catalog_checked_at"] = checked_at
            self._status["catalog_error"] = str(result.get("error") or "")
            return result
        except Exception as exc:  # noqa: BLE001
            logger.exception("catalog metadata check failed")
            self._status["catalog_error"] = str(exc) or type(exc).__name__
            return {"checked": False, "error": self._status["catalog_error"], "checked_at": self._status.get("catalog_checked_at") or ""}

    def run_once(self, *, reason: str = "manual") -> dict:
        with self._lock:
            now = self.now_local()
            hour, minute = parse_hhmm(self.daily_time())
            slot = most_recent_slot(now, hour, minute)
            self._status["last_attempt"] = self.clock()
            try:
                result = self.refresh.run_now(download=True, confirm_space=False)
                failed = int(result.get("failed") or 0)
                nothing_checked = bool(failed) and not result.get("compared")
                ok = result.get("status") in {"done", "done_with_errors"} and not nothing_checked
                message = result.get("message") or result.get("status") or ""
                if ok:
                    self._status.update(
                        last_success=self.clock(),
                        last_result=message,
                        last_error=message if failed else "",
                        failures=0,
                        last_slot=slot.replace(microsecond=0).isoformat(timespec="minutes"),
                    )
                elif result.get("status") == "cancelled":
                    self._status.update(last_stopped=self.clock(), last_result="Stopped before it finished.", last_error="", failures=0)
                else:
                    self._status.update(last_result=message, last_error=result.get("message") or "The refresh did not finish.")
                    self._status["failures"] += 1
            except JobBusy as exc:
                # The Update button got there first. That is not a failure, so look again at the next poll.
                result = {"status": "running", "message": str(exc)}
            except Exception as exc:  # noqa: BLE001
                logger.exception("auto refresh failed")
                self._status.update(last_error=str(exc) or type(exc).__name__, last_result="The refresh did not finish.")
                self._status["failures"] += 1
                result = {"status": "failed", "message": self._status["last_error"]}
            catalog = self._check_catalog()
            self._save()
            return {**self.status(), "reason": reason, "refresh": result, "catalog": catalog}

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
