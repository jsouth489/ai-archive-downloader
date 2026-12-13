"""Scheduled re-hash of archived files to catch bit rot. It never downloads anything.

The scrub walks the files listed in the last exported ARCHIVE-MANIFEST.json, one at a
time, and compares each hash with the manifest. Items that have no manifest entry yet
are walked from their folders: the first pass records a baseline hash in the app data
folder and later passes compare against it. A mismatch is reported and recorded. The
file is never deleted and the item is never queued again.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from app.dedupe import sha256_file
from app.manifest import MANIFEST_NAME
from app.paths import is_os_junk, join_path
from app.util import atomic_write_json, read_json

logger = logging.getLogger(__name__)

FIRST_RUN_DELAY = 1800.0  # a fresh start waits half an hour so it does not hash the whole archive at once
POLL_SECONDS = 30.0
BATCH_FILES = 25
SKIP_NAMES = {".download-complete.json"}


def _iso(epoch: float | None) -> str:
    if not epoch:
        return ""
    return datetime.fromtimestamp(epoch, UTC).replace(microsecond=0).isoformat()


class Scrubber:
    def __init__(self, state, item_lookup, notifications, data_dir: Path, clock=time.time):
        self.state = state
        self.item_lookup = item_lookup  # returns the list of catalog plus custom items
        self.notifications = notifications
        self.cursor_path = Path(data_dir) / "scrub_cursor.json"
        self.baseline_path = Path(data_dir) / "scrub_baseline.json"
        self.clock = clock
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started_at = clock()
        stored = read_json(self.cursor_path) or {}
        self._status = {
            "cursor": str(stored.get("cursor") or ""),
            "in_pass": bool(stored.get("in_pass")),
            "pass_started": float(stored.get("pass_started") or 0),
            "last_pass_finished": float(stored.get("last_pass_finished") or 0),
            "last_path": str(stored.get("last_path") or ""),
            "last_run": float(stored.get("last_run") or 0),
            "checked": int(stored.get("checked") or 0),
            "mismatches": list(stored.get("mismatches") or []),
            "offline": bool(stored.get("offline")),
        }

    # Which files to check, sorted by path so a cursor can resume.
    def targets(self) -> list[dict]:
        base = self.state.base_dir
        records = self.state.snapshot()["items"]
        rows: dict[str, dict] = {}
        manifest = None
        try:
            manifest = json.loads(Path(join_path(base, MANIFEST_NAME)).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            manifest = None
        listed_items = set()
        for item in (manifest or {}).get("items") or []:
            if not isinstance(item, dict):
                continue
            listed_items.add(item.get("id"))
            for entry in item.get("files") or []:
                if isinstance(entry, dict) and entry.get("path") and entry.get("sha256"):
                    rows[str(entry["path"])] = {"path": str(entry["path"]), "id": item.get("id"), "sha256": str(entry["sha256"]).lower()}
        baseline = read_json(self.baseline_path) or {}
        for item in self.item_lookup():
            record = records.get(item["id"]) or {}
            if record.get("status") != "completed" or item["id"] in listed_items or not item.get("relpath"):
                continue
            try:
                root = Path(join_path(base, item["relpath"]))
            except ValueError:
                continue
            try:
                paths = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file() and not {".git", ".parity"} & set(p.parts))
            except OSError:
                continue
            for path in paths:
                if path.name in SKIP_NAMES or is_os_junk(path.relative_to(root) if root.is_dir() else path.name, path):
                    continue
                rel = path.relative_to(Path(base)).as_posix() if path.is_relative_to(Path(base)) else str(path)
                rows.setdefault(rel, {"path": rel, "id": item["id"], "sha256": str(baseline.get(rel) or ""), "baseline": True})
        return [rows[key] for key in sorted(rows)]

    def interval_hours(self) -> int:
        value = self.state.settings().get("scrub_interval_hours", 168)
        try:
            return max(0, int(value if value is not None else 168))
        except (TypeError, ValueError):
            return 0

    def next_run(self) -> float | None:
        hours = self.interval_hours()
        if hours <= 0:
            return None
        if self._status["in_pass"]:
            return self._status["last_run"] + POLL_SECONDS
        last = self._status["last_pass_finished"]
        if not last:
            return self._started_at + FIRST_RUN_DELAY
        return last + hours * 3600

    def due(self, now: float | None = None) -> bool:
        nxt = self.next_run()
        return nxt is not None and (now if now is not None else self.clock()) >= nxt

    def _downloading(self) -> bool:
        return any((rec or {}).get("status") == "downloading" for rec in self.state.snapshot()["items"].values())

    def run_batch(self, max_files: int = BATCH_FILES) -> dict:
        """Hash up to max_files files from the cursor. Returns the status plus this batch's rows."""
        with self._lock:
            now = self.clock()
            targets = self.targets()
            cursor = self._status["cursor"] if self._status["in_pass"] else ""
            if not self._status["in_pass"]:
                self._status.update(in_pass=True, pass_started=now, mismatches=[], checked=0)
            pending = [row for row in targets if row["path"] > cursor] if cursor else targets
            baseline = read_json(self.baseline_path) or {}
            baseline_changed = False
            rows = []
            stamp = _iso(now)
            self._status["offline"] = False
            for row in pending[: max(1, int(max_files))]:
                target = Path(join_path(self.state.base_dir, row["path"]))
                try:
                    if not target.is_file():
                        result = "missing"
                    else:
                        actual = sha256_file(target)
                        if not row["sha256"]:
                            baseline[row["path"]] = actual
                            baseline_changed = True
                            result = "baseline"
                        else:
                            result = "ok" if actual == row["sha256"] else "mismatch"
                except OSError as exc:
                    # A share that dropped. Stop here and pick up from this file next time.
                    self._status["offline"] = True
                    if row.get("id"):
                        self.state.update_record(row["id"], scrub_status="offline", scrub_at=stamp)
                    rows.append({**row, "result": "offline", "error": str(exc)})
                    break
                rows.append({**row, "result": result})
                self._status["cursor"] = row["path"]
                self._status["last_path"] = row["path"]
                self._status["checked"] += 1
                if row.get("id"):
                    if result in {"mismatch", "missing"}:
                        self.state.update_record(row["id"], scrub_status=result, scrub_at=stamp, checksum_status="scrub_mismatch", scrub_path=row["path"])
                        if row["path"] not in self._status["mismatches"]:
                            self._status["mismatches"].append(row["path"])
                            self._notify(row, result)
                    else:
                        current = self.state.snapshot()["items"].get(row["id"]) or {}
                        if current.get("scrub_status") not in {"mismatch", "missing"}:
                            self.state.update_record(row["id"], scrub_status="ok", scrub_at=stamp)
            if baseline_changed:
                atomic_write_json(self.baseline_path, baseline)
            finished = not self._status["offline"] and (not pending or len(pending) <= max(1, int(max_files)))
            if finished:
                self._status.update(in_pass=False, cursor="", last_pass_finished=now)
            self._status["last_run"] = now
            self.state.save()
            atomic_write_json(self.cursor_path, self._status)
            return {**self.status(), "rows": rows}

    def _notify(self, row: dict, result: str) -> None:
        item = next((it for it in self.item_lookup() if it["id"] == row.get("id")), None)
        detail = {"item_id": row.get("id"), "name": (item or {}).get("name") or row.get("id"), "path": row["path"], "result": result}
        try:
            self.notifications.dispatch(self.state.settings(), "scrub_mismatch", detail, run_hook=False)
        except Exception:  # noqa: BLE001
            logger.exception("scrub notification failed")

    def tick(self) -> dict | None:
        if self._downloading() or not self.due():
            return None
        return self.run_batch()

    def status(self) -> dict:
        nxt = self.next_run()
        return {
            "enabled": self.interval_hours() > 0,
            "interval_hours": self.interval_hours(),
            "in_pass": self._status["in_pass"],
            "last_path": self._status["last_path"],
            "last_run_at": _iso(self._status["last_run"]),
            "last_pass_finished_at": _iso(self._status["last_pass_finished"]),
            "next_run_at": _iso(nxt),
            "checked": self._status["checked"],
            "mismatches": list(self._status["mismatches"]),
            "offline": self._status["offline"],
        }

    def start_background(self) -> None:
        if self.interval_hours() <= 0:
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="archive-scrub", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(POLL_SECONDS):
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                logger.exception("scrub loop failed")
