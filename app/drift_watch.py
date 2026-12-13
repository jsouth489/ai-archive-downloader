"""Upstream change alerts: a scheduled drift check that notifies once per change.

Every few hours (the `drift_check_hours` setting, 0 turns it off) the app asks each
upstream for its current revision, for every item that has a pinned or archived
revision. When an upstream has moved since the last alert, one notification goes out
through the usual desktop and webhook channels. The check never downloads anything.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from app.revisions import baseline_revision, upstream_head
from app.util import atomic_write_json, read_json

logger = logging.getLogger(__name__)

FIRST_RUN_DELAY = 600.0  # a fresh install waits ten minutes before its first check
POLL_SECONDS = 60.0


def _iso(epoch: float | None) -> str:
    if not epoch:
        return ""
    return datetime.fromtimestamp(epoch, UTC).replace(microsecond=0).isoformat()


class DriftWatch:
    def __init__(self, catalog, state, custom, fetch, token_getter, notifications, data_dir: Path, clock=time.time):
        self.catalog = catalog
        self.state = state
        self.custom = custom
        self.fetch = fetch
        self.token_getter = token_getter
        self.notifications = notifications
        self.path = Path(data_dir) / "drift_watch.json"
        self.clock = clock
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started_at = clock()
        stored = read_json(self.path) or {}
        self._status = {
            "last_run": float(stored.get("last_run") or 0),
            "checked": int(stored.get("checked") or 0),
            "changed": list(stored.get("changed") or []),
            "error": str(stored.get("error") or ""),
        }

    # The check itself, shared with the Check Upstream Drift button.
    def check(self, items: list[dict] | None = None) -> dict:
        records = self.state.snapshot()["items"]
        if items is None:
            items = [item for item in self.catalog.all_items(self.custom.items()) if baseline_revision(item, records.get(item["id"]))]
        token = self.token_getter() if self.token_getter else None
        rows = []
        for item in items:
            record = self.state.snapshot()["items"].get(item["id"]) or {}
            pinned = (record.get("pinned_revision") or item.get("pinned_revision") or "").strip()
            resolved = (record.get("resolved_revision") or "").strip()
            baseline = pinned or resolved
            row = {"id": item["id"], "name": item.get("name"), "drift": False, "baseline": baseline, "pinned_revision": pinned, "resolved_revision": resolved}
            if not baseline:
                rows.append({**row, "upstream_revision": "", "message": "No pinned or archived revision yet."})
                continue
            upstream = upstream_head(item, self.fetch, token)
            upstream_sha = (upstream.get("sha") or "").strip()
            if not upstream_sha:
                message = upstream.get("error") or "Upstream revision could not be read."
                rows.append({**row, "upstream_revision": record.get("upstream_revision") or "", "message": message, "unreadable": True})
                continue
            drifted = upstream_sha != baseline
            self.state.update_record(item["id"], upstream_revision=upstream_sha, drift=drifted)
            message = "Upstream moved." if drifted else "Upstream matches the archived revision."
            rows.append({**row, "drift": drifted, "upstream_revision": upstream_sha, "message": message})
        self.state.save()
        return {"items": rows, "drifted": sum(1 for row in rows if row.get("drift"))}

    def interval_hours(self) -> int:
        value = self.state.settings().get("drift_check_hours", 24)
        try:
            return max(0, int(value if value is not None else 24))
        except (TypeError, ValueError):
            return 0

    def next_run(self) -> float | None:
        hours = self.interval_hours()
        if hours <= 0:
            return None
        last = self._status["last_run"]
        if not last:
            return self._started_at + FIRST_RUN_DELAY
        return last + hours * 3600

    def due(self, now: float | None = None) -> bool:
        nxt = self.next_run()
        return nxt is not None and (now if now is not None else self.clock()) >= nxt

    def run_once(self) -> dict:
        """Check every item with a revision and alert on changes not alerted before."""
        with self._lock:
            now = self.clock()
            try:
                result = self.check()
                error = ""
            except Exception as exc:  # noqa: BLE001 - a failed run is recorded, never raised into the loop
                logger.exception("drift check failed")
                result, error = {"items": [], "drifted": 0}, str(exc)
            fresh = []
            for row in result["items"]:
                if not row.get("drift"):
                    continue
                record = self.state.record(row["id"])
                if record.get("drift_alerted_revision") == row["upstream_revision"]:
                    continue
                fresh.append(row)
                self.state.update_record(row["id"], drift_alerted_revision=row["upstream_revision"])
            if fresh:
                self.state.save()
                names = [row.get("name") or row["id"] for row in fresh]
                detail = {"names": names, "count": len(fresh), "item_id": fresh[0]["id"]}
                try:
                    self.notifications.dispatch(self.state.settings(), "upstream_changed", detail, run_hook=False)
                except Exception:  # noqa: BLE001
                    logger.exception("upstream change notification failed")
            self._status = {
                "last_run": now,
                "checked": len(result["items"]),
                "changed": [row["id"] for row in result["items"] if row.get("drift")],
                "error": error,
            }
            atomic_write_json(self.path, self._status)
            return {**self.status(), "alerted": [row["id"] for row in fresh]}

    def status(self) -> dict:
        nxt = self.next_run()
        return {
            "enabled": self.interval_hours() > 0,
            "interval_hours": self.interval_hours(),
            "last_run_at": _iso(self._status["last_run"]),
            "next_run_at": _iso(nxt),
            "checked": self._status["checked"],
            "changed": list(self._status["changed"]),
            "error": self._status["error"],
        }

    def start_background(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="archive-drift-watch", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(POLL_SECONDS):
            try:
                if self.due():
                    self.run_once()
            except Exception:  # noqa: BLE001
                logger.exception("drift watch loop failed")
