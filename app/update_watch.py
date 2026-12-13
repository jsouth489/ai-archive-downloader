"""Scheduled catalog update check: looks for new models and releases, never applies them.

When "Auto-check for new models and updates" is on (the `updates_enabled` setting), the
app runs the catalog updater every `updates_interval_hours` hours (1 to 168). New finds
are kept for the Updates drawer, and one notification goes out for each set of finds
that was not announced before. Nothing is added to the catalog or downloaded until the
user applies an update in the app.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from app.util import atomic_write_json, read_json

logger = logging.getLogger(__name__)

FIRST_RUN_DELAY = 900.0  # a fresh start waits fifteen minutes before its first check
POLL_SECONDS = 60.0
MAX_REMEMBERED = 2000
DEFAULT_HOURS = 24


def _iso(epoch: float | None) -> str:
    if not epoch:
        return ""
    return datetime.fromtimestamp(epoch, UTC).replace(microsecond=0).isoformat()


def finding_key(row: dict) -> str:
    """One stable key per find, so the same new model is announced once."""
    return f"{row.get('origin') or ''}|{(row.get('src') or '').strip().lower()}|{(row.get('name') or '').strip().lower()}"


class UpdateWatch:
    def __init__(self, updater, items_getter, state, notifications, data_dir: Path, clock=time.time):
        self.updater = updater
        self.items_getter = items_getter
        self.state = state
        self.notifications = notifications
        self.path = Path(data_dir) / "update_watch.json"
        self.clock = clock
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started_at = clock()
        stored = read_json(self.path) or {}
        self._status = {
            "last_run": float(stored.get("last_run") or 0),
            "found": int(stored.get("found") or 0),
            "error": str(stored.get("error") or ""),
            "alerted": [str(key) for key in stored.get("alerted") or []][-MAX_REMEMBERED:],
            "last_alert": list(stored.get("last_alert") or []),
        }

    def enabled(self) -> bool:
        return bool(self.state.settings().get("updates_enabled"))

    def interval_hours(self) -> int:
        value = self.state.settings().get("updates_interval_hours", DEFAULT_HOURS)
        try:
            hours = int(value if value is not None else DEFAULT_HOURS)
        except (TypeError, ValueError):
            hours = DEFAULT_HOURS
        return min(168, max(1, hours))

    def next_run(self) -> float | None:
        if not self.enabled():
            return None
        last = self._status["last_run"]
        if not last:
            return self._started_at + FIRST_RUN_DELAY
        return last + self.interval_hours() * 3600

    def due(self, now: float | None = None) -> bool:
        nxt = self.next_run()
        return nxt is not None and (now if now is not None else self.clock()) >= nxt

    def run_once(self) -> dict:
        """Check the feed and upstream sources once, and announce finds not announced before."""
        with self._lock:
            now = self.clock()
            error = ""
            try:
                result = self.updater.check(self.items_getter())
                error = str(result.get("error") or "")
            except Exception as exc:  # noqa: BLE001 - a failed run is recorded, never raised into the loop
                logger.exception("catalog update check failed")
                result, error = {"feed_new": [], "upstream_new": []}, str(exc)
            finds = list(result.get("feed_new") or []) + list(result.get("upstream_new") or [])
            alerted = set(self._status["alerted"])
            fresh = [row for row in finds if finding_key(row) not in alerted]
            if fresh:
                names = [str(row.get("name") or row.get("src") or "new item") for row in fresh]
                detail = {"names": names, "count": len(fresh)}
                try:
                    self.notifications.dispatch(self.state.settings(), "updates_available", detail, run_hook=False)
                except Exception:  # noqa: BLE001
                    logger.exception("update notification failed")
                remembered = self._status["alerted"] + [finding_key(row) for row in fresh]
                self._status["alerted"] = remembered[-MAX_REMEMBERED:]
                self._status["last_alert"] = names[:50]
            self._status.update({"last_run": now, "found": len(finds), "error": error})
            atomic_write_json(self.path, self._status)
            return {**self.status(), "announced": len(fresh)}

    def status(self) -> dict:
        nxt = self.next_run()
        return {
            "enabled": self.enabled(),
            "interval_hours": self.interval_hours(),
            "last_run_at": _iso(self._status["last_run"]),
            "next_run_at": _iso(nxt),
            "found": self._status["found"],
            "last_alert": list(self._status["last_alert"]),
            "error": self._status["error"],
        }

    def start_background(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="archive-update-watch", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(POLL_SECONDS):
            try:
                if self.due():
                    self.run_once()
            except Exception:  # noqa: BLE001
                logger.exception("update watch loop failed")
