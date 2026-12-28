"""Background download queue: concurrency, pause, retry, schedule, disk, and throttle."""

from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from app.catalog import DONE_STATUSES, item_status, queue_warnings
from app.checksums import checksum_outcome, local_path, verify_item
from app.downloaders import build_spec, clear_complete_marker, read_complete_marker, write_complete_marker
from app.logstore import LogStore
from app.notifications import NotificationCenter
from app.pickle_scan import scan_item
from app.policy import evaluate as evaluate_policy
from app.policy import get_policy
from app.revisions import resolve_local_revision
from app.risk import scan_formats
from app.schedule import window_is_open, window_message
from app.second_opinion import disagrees
from app.throttle import RateLimiter
from app.util import backoff_seconds, is_transient_error, redact

RETRY_WORDS = {
    "mismatch": "checksum mismatch",
    "incomplete": "missing files",
    "disagreement": "the two checks disagreed",
    "error": "the archive folder could not be reached",
}

logger = logging.getLogger("archive.queue")
HEARTBEAT_RETRY_SECONDS = 15.0


class SpaceRequired(Exception):
    def __init__(self, preflight: dict):
        super().__init__(preflight.get("message") or "Not enough free space")
        self.preflight = preflight


PREFLIGHT_MEASURE_SECONDS = 2.0


def _partial_bytes(base_dir: str, relpath: str, deadline: float) -> int | None:
    """Bytes already on disk for one item, or None once the time budget runs out."""
    from app.paths import join_path

    try:
        target = Path(join_path(base_dir, relpath))
    except ValueError:
        return 0
    total = 0
    try:
        partial = Path(str(target) + ".partial")
        if partial.is_file():
            total += partial.stat().st_size
        if target.is_file():
            return total + target.stat().st_size
        if not target.is_dir():
            return total
        for child in target.rglob("*"):
            if time.monotonic() > deadline:
                return None
            if child.is_file():
                total += child.stat().st_size
    except OSError:
        return None
    return total


class QueueError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class SystemClock:
    def now(self) -> datetime:
        return datetime.now()

    def monotonic(self) -> float:
        return time.monotonic()


class QueueManager:
    def __init__(self, catalog, state, custom, downloader, clock, disk, token_getter, checksum_fetch=None, notifications=None, second_opinion=None):
        self.catalog = catalog
        self.state = state
        self.custom = custom
        self.downloader = downloader
        self.clock = clock
        self.disk = disk
        self.token_getter = token_getter
        self.civitai_token_getter = None  # set by create_app; only Civitai items get this token
        self.checksum_fetch = checksum_fetch
        self.notifications = notifications or NotificationCenter()
        # Optional callable(item, base_dir, token) that runs hf cache verify as an independent check.
        self.second_opinion = second_opinion
        self.limiter = RateLimiter(clock)
        self._lock = threading.RLock()
        self._handles: dict = {}
        self._logs: dict[str, list[str]] = {}
        self.logstore = LogStore(lambda: self.state.base_dir)
        self._log_offline_noted = False
        self._samples: dict[str, tuple[float, int]] = {}
        self._limit_sig = None
        # Hashing a large model takes minutes, so it runs off the queue lock once the loop is running.
        self._verifier: ThreadPoolExecutor | None = None
        self.disk_hold = False
        self.disk_message = ""
        self.free_bytes: int | None = None
        self._stop = False
        self._thread: threading.Thread | None = None
        self._saw_work = False
        self._drain_announced = False
        self.drain_hooks: list = []  # called once each time the queue finishes
        self._configure_limiter()

    def start_background(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop = False
        if self._verifier is None:
            self._verifier = ThreadPoolExecutor(max_workers=1, thread_name_prefix="archive-verify")
        self._thread = threading.Thread(target=self._loop, name="archive-queue", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._stop = True
        if self._verifier is not None:
            self._verifier.shutdown(wait=False, cancel_futures=True)
            self._verifier = None
        with self._lock:
            for handle in list(self._handles.values()):
                try:
                    handle.cancel()
                except Exception:
                    logger.exception("cancel during shutdown")
            self._handles.clear()
            if self.state.writable:
                self.state.save()
            self.state.release_lock()

    def _loop(self) -> None:
        while not self._stop:
            try:
                self.tick()
            except Exception:
                logger.exception("queue tick failed")
            time.sleep(0.25)

    def _configure_limiter(self) -> None:
        settings = self.state.settings()
        signature = (bool(settings.get("throttle_enabled")), float(settings.get("throttle_mbps") or 0))
        if signature != self._limit_sig:
            self._limit_sig = signature
            self.limiter.configure(signature[0], signature[1])

    def update_settings(self, values: dict) -> dict:
        with self._lock:
            current = self.state.update_settings(values)
            self._configure_limiter()
            return current

    def tick(self) -> None:
        with self._lock:
            if not self.state.writable:
                # Another copy holds this archive. Nothing downloads here; the save below only
                # renews the attempt to take the archive once that copy stops.
                self.state.save_if_due(HEARTBEAT_RETRY_SECONDS)
                return
            before = self._status_signature()
            self._poll()
            self._resume_checks()
            self._refresh_disk()
            self._apply_window()
            self._promote_retries()
            if not self.disk_hold and self._window_open():
                self._fill()
            # Write at once when an item changed status; plain progress is written every few seconds.
            if self._status_signature() != before:
                self.state.save()
            else:
                self.state.save_if_due()

    def _status_signature(self) -> tuple:
        items = self.state.snapshot()["items"]
        return tuple(sorted((key, (value or {}).get("status")) for key, value in items.items())), tuple(self.state.queue())

    def enqueue(self, item_ids: list[str], *, confirm_space: bool = False, force: bool = False, reserved: int = 0) -> dict:
        with self._lock:
            accepted = []
            skipped = []
            for item_id in item_ids:
                item = self._item(item_id)
                if item is None:
                    raise QueueError(f"Unknown item {item_id}")
                if item.get("method") == "manual":
                    skipped.append({"id": item_id, "reason": "manual"})
                    continue
                record = self.state.snapshot()["items"].get(item_id) or {}
                status = item_status(item, record)
                if status in DONE_STATUSES and not force:
                    skipped.append({"id": item_id, "reason": status})
                    continue
                if status == "downloading":
                    skipped.append({"id": item_id, "reason": "downloading"})
                    continue
                blocked = evaluate_policy(item, record, get_policy(self.state.settings()))
                if blocked:
                    skipped.append({"id": item_id, "reason": "policy", "detail": blocked})
                    continue
                accepted.append(item_id)
            preflight = self.preflight(accepted, reserved)
            if accepted and not preflight["ok"] and not confirm_space:
                raise SpaceRequired(preflight)
            queue = self.state.queue()
            for item_id in accepted:
                if item_id not in queue:
                    queue.append(item_id)
                self.state.update_record(item_id, status="queued", error=None, auto_retry=False, on_nas=False, checksum_retries=0, policy_blocked=None)
            self.state.set_queue(queue)
            warnings = queue_warnings(self.catalog, self.custom.items(), accepted, self.state.snapshot()["items"])
            if accepted:
                self._saw_work = True
                self._drain_announced = False
            self.state.save()
            return {"queued": accepted, "skipped": skipped, "warnings": warnings, "preflight": preflight}

    def preflight(self, item_ids: list[str], reserved: int = 0) -> dict:
        """Compare free space with what these items still need. `reserved` is space other queued files will take."""
        need = 0
        already = 0
        update_bytes = 0
        measured = True
        deadline = time.monotonic() + PREFLIGHT_MEASURE_SECONDS
        records = self.state.snapshot()["items"]
        for item_id in item_ids:
            item = self._item(item_id)
            if not item or item.get("method") == "manual":
                continue
            record = records.get(item_id) or {}
            status = item_status(item, record)
            if status in DONE_STATUSES:
                # An update keeps the archived files and adds the newer ones beside them until it finishes.
                update_bytes += int((record.get("update_plan") or {}).get("bytes") or 0)
                continue
            estimate = int(item.get("size_bytes_est") or 0)
            need += estimate
            if measured and item.get("relpath"):
                on_disk = _partial_bytes(self.state.base_dir, item["relpath"], deadline)
                if on_disk is None:
                    measured = False
                else:
                    already += min(on_disk, estimate)
        if not measured:
            already = 0
        need = max(0, need - already) + update_bytes + max(0, reserved)
        reserve = int(float(self.state.settings().get("min_free_gb") or 0) * 1_000_000_000)
        free = self.disk.free_bytes(self.state.base_dir)
        base = {"need_bytes": need, "already_bytes": already, "reserve_bytes": reserve}
        if free is None:
            # Unmeasured is not the same as enough: ask before queueing, the same way as a short drive.
            return {
                "ok": False,
                "unmeasured": True,
                "free_bytes": None,
                **base,
                "message": "Free space could not be measured, so this app cannot tell whether the selection fits. "
                "The archive folder may be offline. Check the drive, or queue anyway.",
            }
        ok = free >= need + reserve
        if ok:
            message = "Free space covers this selection and keeps the free-space reserve."
        elif free >= need:
            message = "This selection fits, but it would leave less than the free-space reserve you set in Settings."
        else:
            message = "Free space is lower than this selection's estimated size."
        return {"ok": ok, "free_bytes": free, **base, "message": message}

    def pause(self, item_id: str) -> None:
        with self._lock:
            self._pause(item_id, disk_paused=False, schedule_paused=False)
            self.state.save()

    def resume(self, item_id: str) -> None:
        with self._lock:
            self._resume(item_id)
            self.state.save()

    def cancel(self, item_id: str) -> None:
        with self._lock:
            handle = self._handles.pop(item_id, None)
            if handle:
                handle.cancel()
            self.state.update_record(item_id, status="cancelled", auto_retry=False, error=None, update_plan=None)
            self.state.save()

    def apply_update(self, item_id: str, plan: dict, *, confirm_space: bool = False, reserved: int = 0) -> dict:
        """Queue only the files an upstream diff found, at the newest revision. Never deletes files."""
        with self._lock:
            item = self._item(item_id)
            if item is None:
                raise QueueError(f"Unknown item {item_id}")
            record = self.state.snapshot()["items"].get(item_id) or {}
            if record.get("pinned_revision") or item.get("pinned_revision"):
                raise QueueError("This item is pinned to a revision. Unpin it first, then update it.")
            if item_status(item, record) in {"downloading", "verifying"}:
                raise QueueError("This item is downloading now. Update it once it finishes.")
            needs_fetch = plan.get("fetch") if plan.get("method") else bool(plan.get("include"))
            if not needs_fetch:
                fields = {"drift": False, "update_plan": None}
                if plan.get("method") == "http":
                    if str(plan.get("revision") or "").startswith("sha256:"):
                        fields["asset_digest"] = plan["revision"]
                else:
                    fields["resolved_revision"] = plan.get("revision") or record.get("resolved_revision")
                self.state.update_record(item_id, **fields)
                self.state.save()
                return {"queued": [], "skipped": [], "warnings": [], "message": "Nothing to fetch. The archive already has every file."}
            self.state.update_record(item_id, update_plan=plan)
            try:
                result = self.enqueue([item_id], confirm_space=confirm_space, force=True, reserved=reserved)
            except Exception:
                self.state.update_record(item_id, update_plan=None)
                raise
            if plan.get("method") == "git":
                self._append_logs(item_id, [f"Update queued: fetch and check out {plan.get('revision')}."])
            else:
                self._append_logs(item_id, [f"Update queued: {plan.get('files', len(plan['include']))} files at revision {plan.get('revision')}."])
            return result

    def retry(self, item_id: str) -> None:
        with self._lock:
            self.state.update_record(item_id, status="queued", auto_retry=False, error=None, checksum_retries=0, policy_blocked=None)
            queue = self.state.queue()
            if item_id not in queue:
                queue.append(item_id)
                self.state.set_queue(queue)
            self.state.save()

    def relock(self, item_id: str) -> None:
        """Queue a wheel capture again on purpose, so it downloads for the current target and writes a new lock."""
        item = self._item(item_id)
        if item is None:
            raise QueueError("Unknown item.")
        if item.get("method") != "pip":
            raise QueueError("Only wheel downloads can be relocked.")
        self.retry(item_id)

    def pause_all(self) -> None:
        with self._lock:
            for item_id in list(self.state.queue()):
                status = (self.state.snapshot()["items"].get(item_id) or {}).get("status")
                if status in {"queued", "downloading"}:
                    self._pause(item_id, disk_paused=False, schedule_paused=False)
            self.state.save()

    def resume_all(self) -> None:
        with self._lock:
            for item_id in list(self.state.queue()):
                status = (self.state.snapshot()["items"].get(item_id) or {}).get("status")
                if status == "paused":
                    self._resume(item_id)
            self.state.save()

    def reorder(self, item_id: str, direction: str) -> list[str]:
        with self._lock:
            queue = self.state.queue()
            if item_id not in queue:
                raise QueueError("That item is not in the queue.")
            index = queue.index(item_id)
            if direction == "up" and index > 0:
                queue[index - 1], queue[index] = queue[index], queue[index - 1]
            elif direction == "down" and index < len(queue) - 1:
                queue[index + 1], queue[index] = queue[index], queue[index + 1]
            elif direction == "top":
                queue.insert(0, queue.pop(index))
            elif direction == "bottom":
                queue.append(queue.pop(index))
            else:
                raise QueueError("direction must be up, down, top, or bottom")
            self.state.set_queue(queue)
            self.state.save()
            return queue

    def mark_on_nas(self, item_id: str, enabled: bool) -> None:
        with self._lock:
            item = self._item(item_id)
            if item is None:
                raise QueueError(f"Unknown item {item_id}")
            if item.get("method") == "manual":
                raise QueueError("Manual installers are tracked on the Manual tab.")
            if enabled:
                handle = self._handles.pop(item_id, None)
                if handle:
                    handle.cancel()
                queue = [row for row in self.state.queue() if row != item_id]
                self.state.set_queue(queue)
                self.state.update_record(item_id, status="on_nas", on_nas=True, auto_retry=False, error=None)
            else:
                status = "started" if item.get("started") else "not_started"
                self.state.update_record(item_id, status=status, on_nas=False)
            self.state.save()

    def forget(self, item_id: str) -> None:
        with self._lock:
            handle = self._handles.pop(item_id, None)
            if handle:
                handle.cancel()
            self.state.set_queue([row for row in self.state.queue() if row != item_id])
            self.state.delete_record(item_id)
            self._logs.pop(item_id, None)
            self.state.save()

    def delete_files(self, item_id: str) -> dict:
        """Remove an item's files from the archive and forget its record. The catalog row stays."""
        from app.item_files import ItemFilesError, delete_item_files

        with self._lock:
            item = self._item(item_id)
            if item is None:
                raise QueueError(f"Unknown item {item_id}")
            if item.get("method") == "manual":
                raise QueueError("Manual installers are tracked on the Manual tab.")
            if not self.state.writable:
                raise QueueError(f"{self.state.hold_reason()}, so nothing was deleted.")
            record = self.state.snapshot()["items"].get(item_id)
            if item_status(item, record) in {"downloading", "verifying"}:
                raise QueueError("This item is downloading now. Cancel it first, then delete its files.")
            handle = self._handles.pop(item_id, None)
            if handle:
                handle.cancel()
            self.state.set_queue([row for row in self.state.queue() if row != item_id])
            try:
                result = delete_item_files(self.state.base_dir, item, self.catalog.all_items(self.custom.items()))
            except (ItemFilesError, OSError) as exc:
                raise QueueError(str(exc)) from exc
            self.state.delete_record(item_id)
            self._append_logs(item_id, [f"Deleted {result['files']} file(s) from the archive."])
            self.state.save()
            return result

    def note(self, item_id: str, line: str) -> None:
        """Add one line to an item's log, such as who queued it."""
        with self._lock:
            self._append_logs(item_id, [line])

    def logs(self, item_id: str) -> list[str]:
        with self._lock:
            lines = list(self._logs.get(item_id) or [])
        if lines:
            return lines
        # After a restart memory is empty, so the log file on the archive has the last reason.
        return self.logstore.tail(item_id)

    def resolve_pack(self, pack_id: str) -> list[str]:
        custom_items = self.custom.items()
        if pack_id in self.catalog.packs or pack_id == "unpacked":
            if pack_id == "unpacked":
                return [item["id"] for item in custom_items if not item.get("pack_id")]
            return self.catalog.pack_item_ids(pack_id, custom_items)
        ids = [item["id"] for item in custom_items if item.get("pack_id") == pack_id]
        if not ids and pack_id not in {pack["id"] for pack in self.custom.packs()}:
            raise QueueError(f"Unknown pack {pack_id}")
        return ids

    def snapshot(self) -> dict:
        with self._lock:
            data = self.state.snapshot()
            custom_items = self.custom.items()
            items = self.catalog.all_items(custom_items)
            records = data["items"]
            statuses = {}
            done = 0
            downloadable = 0
            bytes_downloaded = 0
            bytes_catalog = 0
            bytes_selected = 0
            speed = 0.0
            for item in items:
                record = records.get(item["id"]) or {}
                status = item_status(item, record)
                statuses[item["id"]] = {
                    "status": status,
                    "bytes_done": int(record.get("bytes_done") or 0),
                    "bytes_total": int(record.get("bytes_total") or item.get("size_bytes_est") or 0),
                    "error": record.get("error"),
                    "attempts": int(record.get("attempts") or 0),
                    "speed_bps": record.get("speed_bps") or 0,
                    "eta_seconds": record.get("eta_seconds"),
                    "checksum_status": record.get("checksum_status") or "",
                    "checksum_retries": int(record.get("checksum_retries") or 0),
                    "pinned_revision": record.get("pinned_revision") or item.get("pinned_revision") or "",
                    "resolved_revision": record.get("resolved_revision") or "",
                    "upstream_revision": record.get("upstream_revision") or "",
                    "drift": bool(record.get("drift")),
                    "second_opinion": record.get("second_opinion") or "",
                    "second_opinion_detail": record.get("second_opinion_detail") or "",
                    "update_pending": bool(record.get("update_plan")),
                }
                if item.get("method") == "manual":
                    continue
                downloadable += 1
                estimate = int(item.get("size_bytes_est") or 0)
                bytes_catalog += estimate
                transferred = int(record.get("bytes_done") or 0)
                bytes_downloaded += transferred
                if status in DONE_STATUSES and transferred == 0:
                    bytes_downloaded += estimate
                if status in {"queued", "downloading", "paused"}:
                    remaining = estimate - transferred
                    if remaining > 0:
                        bytes_selected += remaining
                if status == "downloading":
                    speed += float(record.get("speed_bps") or 0)
                if status in DONE_STATUSES:
                    done += 1
            eta = (bytes_selected / speed) if speed > 0 and bytes_selected else None
            hour = self.clock.now().hour
            settings = data["settings"]
            open_now = self._window_open(settings)
            packs = self._pack_rows(items, statuses)
            queue_rows = []
            for position, item_id in enumerate(data["queue"]):
                item = self._item(item_id)
                info = statuses.get(item_id) or {}
                queue_rows.append(
                    {
                        "id": item_id,
                        "position": position,
                        "name": item["name"] if item else item_id,
                        "method": item.get("method") if item else "",
                        "suite": item.get("suite") if item else None,
                        **info,
                    }
                )
            return {
                "base_dir": self.state.base_dir,
                "base_dir_chosen": self.state.chosen,
                "settings": settings,
                "totals": {
                    "catalog_items": len(items),
                    "builtin_items": len(self.catalog.items),
                    "downloadable": downloadable,
                    "done": done,
                    "bytes_downloaded": bytes_downloaded,
                    "bytes_selected": bytes_selected,
                    "bytes_catalog": bytes_catalog,
                    "speed_bps": speed,
                    "eta_seconds": eta,
                },
                "item_status": statuses,
                "packs": packs,
                "queue": queue_rows,
                "disk": {"free_bytes": self.free_bytes, "hold": self.disk_hold, "message": self.disk_message},
                "schedule": {
                    "open": open_now,
                    "message": window_message(
                        hour,
                        int(settings["schedule_start_hour"]),
                        int(settings["schedule_end_hour"]),
                        bool(settings["schedule_enabled"]),
                        bool(settings["schedule_override"]),
                        self.clock.now().weekday(),
                        settings.get("schedule_days"),
                    ),
                },
                "state_warning": self.state.warning,
                "archive_lock": self.state.archive_lock.status() if self.state.chosen else {"held_by_other": False, "message": ""},
                "custom_warning": self.custom.warning,
                "manual_checks": data["manual_checks"],
                "presets": data["presets"],
            }

    def _pack_rows(self, items: list[dict], statuses: dict) -> list[dict]:
        custom_items = [item for item in items if item.get("custom")]
        rows = []
        pack_list = list(self.catalog.data["packs"]) + [
            {
                "id": pack["id"],
                "number": None,
                "title": pack["title"],
                "suite": pack.get("suite"),
                "giant": False,
                "custom": True,
                "item_ids": [item["id"] for item in custom_items if item.get("pack_id") == pack["id"]],
            }
            for pack in self.custom.packs()
        ]
        unpacked = [item["id"] for item in custom_items if not item.get("pack_id")]
        if unpacked:
            pack_list.append(
                {
                    "id": "unpacked",
                    "number": None,
                    "title": "Custom items not in a pack",
                    "suite": None,
                    "giant": False,
                    "custom": True,
                    "item_ids": unpacked,
                }
            )
        by_id = {item["id"]: item for item in items}
        for pack in pack_list:
            ids = list(pack.get("item_ids") or [])
            if pack["id"] in self.catalog.packs:
                ids = self.catalog.pack_item_ids(pack["id"], custom_items)
            gb = 0.0
            gb_done = 0.0
            done = 0
            for item_id in ids:
                item = by_id.get(item_id)
                if not item:
                    continue
                gb += float(item.get("gb") or 0)
                status = (statuses.get(item_id) or {}).get("status")
                if status in DONE_STATUSES:
                    done += 1
                    gb_done += float(item.get("gb") or 0)
            rows.append(
                {
                    "id": pack["id"],
                    "number": pack.get("number"),
                    "title": pack["title"],
                    "suite": pack.get("suite"),
                    "giant": bool(pack.get("giant")),
                    "custom": bool(pack.get("custom")),
                    "item_ids": ids,
                    "items_total": len(ids),
                    "items_done": done,
                    "gb": round(gb, 4),
                    "gb_done": round(gb_done, 4),
                }
            )
        return rows

    def _poll(self) -> None:
        settings = self.state.settings()
        share = 0.0
        if settings.get("throttle_enabled"):
            share = float(settings.get("throttle_mbps") or 0) * 1_000_000 / max(1, int(settings.get("max_concurrent") or 1))
        for item_id, handle in list(self._handles.items()):
            progress = handle.poll()
            self._append_logs(item_id, progress.logs)
            speed, eta = self._measure_speed(item_id, progress.bytes_done, progress.bytes_total)
            self.state.update_record(
                item_id,
                bytes_done=progress.bytes_done,
                bytes_total=progress.bytes_total or 0,
                speed_bps=speed,
                eta_seconds=eta,
            )
            if progress.paused or progress.cancelled:
                continue
            if getattr(progress, "record", None):
                self.state.update_record(item_id, **progress.record)
            if progress.finished:
                spec = self._handles[item_id].spec if hasattr(handle, "spec") else None
                if spec is not None:
                    try:
                        write_complete_marker(spec, progress.bytes_done)
                    except OSError as exc:
                        logger.warning("could not write completion marker: %s", exc)
                self._handles.pop(item_id, None)
                self._finish_download(item_id)
                continue
            if progress.failed:
                record = self.state.snapshot()["items"].get(item_id) or {}
                attempts = int(record.get("attempts") or 1)
                transient = progress.transient if progress.transient is not None else is_transient_error(progress.error or "")
                auto = bool(transient) and attempts < int(settings.get("max_retries") or 0)
                delay = backoff_seconds(attempts, float(settings.get("retry_base_seconds") or 5), float(settings.get("retry_cap_seconds") or 300))
                delay = max(delay, float(getattr(progress, "retry_after", 0) or 0))
                self.state.update_record(
                    item_id,
                    status="failed",
                    error=progress.error,
                    auto_retry=auto,
                    next_retry_at=(self.clock.monotonic() + delay) if auto else None,
                    speed_bps=0,
                )
                self._append_logs(item_id, [progress.error or "failed"])
                self._handles.pop(item_id, None)
                if not auto:
                    item = self._item(item_id)
                    self._notify(
                        "item_failed",
                        {
                            "item_id": item_id,
                            "name": (item or {}).get("name") or item_id,
                            "error": progress.error or "failed",
                        },
                    )
                    self._after_terminal()
                continue
            if share and speed > share * 1.5 and not getattr(handle, "throttle_noted", False):
                # Hugging Face, git and docker downloads cannot be slowed from outside. Stopping and
                # restarting them used to waste work, so the cap is reported instead of enforced.
                handle.throttle_noted = True
                self._append_logs(item_id, ["The speed cap only applies to direct file downloads, not to this one."])

    def _refresh_disk(self) -> None:
        settings = self.state.settings()
        free = self.disk.free_bytes(self.state.base_dir)
        self.free_bytes = free
        threshold = float(settings.get("min_free_gb") or 0) * 1_000_000_000
        if free is None:
            self.disk_hold = False
            self.disk_message = "Free space could not be measured."
            return
        if threshold > 0 and free < threshold:
            newly = not self.disk_hold
            self.disk_hold = True
            self.disk_message = f"Auto-paused because free space is below {settings.get('min_free_gb')} GB."
            if newly:
                self._notify("disk_hold", {"message": self.disk_message, "free_bytes": free})
            for item_id in list(self.state.queue()):
                status = (self.state.snapshot()["items"].get(item_id) or {}).get("status")
                if status == "downloading":
                    self._pause(item_id, disk_paused=True, schedule_paused=False)
                    self.state.update_record(item_id, error=self.disk_message, disk_paused=True)
        else:
            was = self.disk_hold
            self.disk_hold = False
            self.disk_message = "Free space is above the pause threshold."
            if was:
                self._release_flag("disk_paused")

    def _apply_window(self) -> None:
        settings = self.state.settings()
        if self._window_open(settings):
            self._release_flag("schedule_paused")
            return
        if not settings.get("schedule_enabled"):
            return
        message = "Paused because the download window is closed."
        for item_id in list(self.state.queue()):
            status = (self.state.snapshot()["items"].get(item_id) or {}).get("status")
            if status == "downloading":
                self._pause(item_id, disk_paused=False, schedule_paused=True)
                self.state.update_record(item_id, error=message, schedule_paused=True)

    def _release_flag(self, flag: str) -> None:
        for item_id in list(self.state.queue()):
            record = self.state.snapshot()["items"].get(item_id) or {}
            if record.get(flag) and record.get("status") == "paused":
                self._resume(item_id)
                self.state.update_record(item_id, **{flag: False, "error": None})

    def _promote_retries(self) -> None:
        now = self.clock.monotonic()
        for item_id in list(self.state.queue()):
            record = self.state.snapshot()["items"].get(item_id) or {}
            if record.get("status") == "failed" and record.get("auto_retry"):
                if now >= float(record.get("next_retry_at") or 0):
                    self.state.update_record(item_id, status="queued", auto_retry=False)

    def _fill(self) -> None:
        if not self.state.chosen:
            return  # Nothing downloads until the user picks where it goes.
        settings = self.state.settings()
        limit = max(1, int(settings.get("max_concurrent") or 1))
        running = 0
        for item_id in self.state.queue():
            if (self.state.snapshot()["items"].get(item_id) or {}).get("status") == "downloading":
                running += 1
        now = self.clock.monotonic()
        for item_id in list(self.state.queue()):
            if running >= limit:
                return
            record = self.state.snapshot()["items"].get(item_id) or {}
            if record.get("status") != "queued":
                continue
            if float(record.get("throttle_until") or 0) > now:
                continue
            if self._start(item_id):
                running += 1

    def _resume_checks(self) -> None:
        """After a restart, run the check again for downloads that had finished. Never download them again."""
        for item_id, record in list(self.state.snapshot()["items"].items()):
            if record.get("resume_check") and record.get("status") == "verifying":
                self.state.update_record(item_id, resume_check=None)
                self._append_logs(item_id, ["The app stopped while checking this download. Checking it again."])
                self._finish_download(item_id)
            elif record.get("interrupted_download") and record.get("status") == "queued":
                self.state.update_record(item_id, interrupted_download=None)
                item = self._item(item_id)
                if item is None:
                    continue
                try:
                    spec = build_spec(dict(item), self.state.base_dir, self.state.settings())
                except Exception:  # noqa: BLE001, S112 - _start reports a bad spec when it runs
                    continue
                if read_complete_marker(spec) is None:
                    continue  # the transfer had not finished, so it resumes as usual
                self._append_logs(item_id, ["The transfer had finished before the app stopped. Checking it instead of downloading again."])
                self.state.update_record(item_id, error=None)
                self._finish_download(item_id)
            elif record.get("resume_check") or record.get("interrupted_download"):
                self.state.update_record(item_id, resume_check=None, interrupted_download=None)

    def _start(self, item_id: str) -> bool:
        item = self._item(item_id)
        if item is None:
            return False
        item = dict(item)
        record = self.state.snapshot()["items"].get(item_id) or {}
        if record.get("pinned_revision"):
            item["pinned_revision"] = record["pinned_revision"]
        if record.get("upstream_url") and item.get("method") == "http":
            item["download_url"] = record["upstream_url"]  # a release file updated earlier keeps its newer address
        plan = record.get("update_plan")
        if isinstance(plan, dict) and plan.get("method") == "git" and plan.get("revision"):
            item["pinned_revision"] = plan["revision"]  # fetch, then check out exactly the commit that was reviewed
        elif isinstance(plan, dict) and plan.get("method") == "docker" and plan.get("revision"):
            item["pinned_revision"] = plan["revision"]  # pull by digest, so the saved image is the one reviewed
        elif isinstance(plan, dict) and plan.get("method") == "http" and plan.get("url"):
            item["download_url"] = plan["url"]
        elif isinstance(plan, dict) and plan.get("include") and plan.get("revision"):
            # An upstream update fetches only the files the diff found, at that exact commit.
            item.update(include=list(plan["include"]), exclude=[], pinned_revision=plan["revision"])
        settings = self.state.settings()
        if item.get("gated") and not (self.token_getter() if self.token_getter else None):
            self.state.update_record(
                item_id,
                status="failed",
                error=(
                    f"{item.get('name') or item_id} is gated. Paste a Hugging Face token with Set Token / Log In, "
                    "accept the license on the model page at https://huggingface.co/settings/tokens, then retry."
                ),
                auto_retry=False,
            )
            return False
        try:
            spec = build_spec(item, self.state.base_dir, settings)
            # A new transfer has not finished yet, so an old marker must not say it has.
            clear_complete_marker(spec)
            handle = self.downloader.start(spec, self.limiter, self._download_token(item))
        except Exception as exc:  # noqa: BLE001
            record = self.state.snapshot()["items"].get(item_id) or {}
            self.state.update_record(
                item_id,
                status="failed",
                error=str(exc),
                attempts=int(record.get("attempts") or 0) + 1,
                auto_retry=False,
            )
            return False
        self._handles[item_id] = handle
        record = self.state.snapshot()["items"].get(item_id) or {}
        self.state.update_record(
            item_id,
            status="downloading",
            attempts=int(record.get("attempts") or 0) + 1,
            error=None,
            auto_retry=False,
            throttle_until=None,
        )
        self._append_logs(item_id, [f"started {item.get('name')}"])
        return True

    def _pause(self, item_id: str, *, disk_paused: bool, schedule_paused: bool) -> None:
        handle = self._handles.pop(item_id, None)
        if handle:
            try:
                handle.pause()
            except Exception:
                logger.exception("pause failed")
        self.state.update_record(
            item_id,
            status="paused",
            speed_bps=0,
            disk_paused=disk_paused,
            schedule_paused=schedule_paused,
        )

    def _resume(self, item_id: str) -> None:
        self.state.update_record(item_id, status="queued", disk_paused=False, schedule_paused=False, error=None)
        queue = self.state.queue()
        if item_id not in queue:
            queue.append(item_id)
            self.state.set_queue(queue)

    def _drop_from_queue(self, item_id: str) -> None:
        self.state.set_queue([row for row in self.state.queue() if row != item_id])

    def _window_open(self, settings: dict | None = None) -> bool:
        settings = settings or self.state.settings()
        return window_is_open(
            self.clock.now().hour,
            int(settings.get("schedule_start_hour") or 0),
            int(settings.get("schedule_end_hour") or 0),
            bool(settings.get("schedule_enabled")),
            bool(settings.get("schedule_override")),
            self.clock.now().weekday(),
            settings.get("schedule_days"),
        )

    def _measure_speed(self, item_id: str, done: int, total: int | None) -> tuple[float, float | None]:
        now = self.clock.monotonic()
        previous = self._samples.get(item_id)
        self._samples[item_id] = (now, done)
        if not previous:
            return 0.0, None
        elapsed = now - previous[0]
        if elapsed <= 0:
            return 0.0, None
        speed = max(0.0, (done - previous[1]) / elapsed)
        if not total or speed <= 0:
            return speed, None
        remaining = max(0, int(total) - int(done))
        return speed, remaining / speed if remaining else 0

    def _download_token(self, item: dict) -> str | None:
        """Each source gets only its own token: Civitai's for Civitai files, Hugging Face's otherwise."""
        if item.get("source") == "civitai":
            return self.civitai_token_getter() if self.civitai_token_getter else None
        if item.get("method") in {"modelscope", "ollama"}:
            return None
        return self.token_getter() if self.token_getter else None

    def _append_logs(self, item_id: str, lines: list[str]) -> None:
        if not lines:
            return
        bucket = self._logs.setdefault(item_id, [])
        try:
            secret = self.token_getter() if self.token_getter else None
            other = self.civitai_token_getter() if self.civitai_token_getter else None
        except Exception:  # noqa: BLE001 - a token lookup never blocks a log line
            secret, other = None, None
        fresh = []
        for line in lines:
            if not line:
                continue
            line = redact(redact(line, secret), other)
            if bucket and bucket[-1] == line:
                continue
            bucket.append(line)
            fresh.append(line)
        if len(bucket) > 300:
            self._logs[item_id] = bucket[-300:]
        if fresh and not self.logstore.append(item_id, fresh) and not self._log_offline_noted:
            self._log_offline_noted = True
            self._logs[item_id].append(f"Log file could not be written to the archive, so this log is kept in memory only: {self.logstore.offline_error}")

    def _finish_download(self, item_id: str) -> None:
        item = self._item(item_id)
        if item is None:
            self._mark_completed(item_id)
            return
        merged = dict(item)
        record = self.state.snapshot()["items"].get(item_id) or {}
        if record.get("pinned_revision"):
            merged["pinned_revision"] = record["pinned_revision"]
        plan = record.get("update_plan")
        if isinstance(plan, dict) and plan.get("revision") and plan.get("method") != "http":
            merged["pinned_revision"] = plan["revision"]  # check the files against the commit just fetched
        verify = bool(self.state.settings().get("auto_verify_checksums", True))
        if self._verifier is not None:
            self.state.update_record(item_id, status="verifying", speed_bps=0, eta_seconds=None)
            self._append_logs(item_id, ["Checking the download against upstream checksums."])
            self._verifier.submit(self._background_finish, item_id, merged, verify)
            return
        self._capture_revision(item_id, merged)
        formats = self._scan_formats(merged)
        if formats is not None:
            self.state.update_record(item_id, local_formats=formats)
        self._record_pickle_scan(item_id, merged, self._scan_pickles(merged, formats))
        if verify:
            merged.setdefault("resolved_revision", (self.state.snapshot()["items"].get(item_id) or {}).get("resolved_revision"))
            result = self._check_checksums(merged)
            second = self._run_second_opinion(merged, result)
            self._record_second_opinion(item_id, second)
            self._apply_verification(item_id, result, second)
        else:
            self._complete_unless_blocked(item_id)

    def _background_finish(self, item_id: str, item: dict, verify: bool) -> None:
        """Runs on the verify worker. Network and hashing happen without the queue lock."""
        try:
            found = self._lookup_revision(item)
            result = None
            if verify:
                if found and found.get("sha"):
                    item = {**item, "resolved_revision": found["sha"]}
                result = self._check_checksums(item)
            second = self._run_second_opinion(item, result) if verify else None
            formats = self._scan_formats(item)
            scan = self._scan_pickles(item, formats)
            with self._lock:
                record = self.state.snapshot()["items"].get(item_id) or {}
                if record.get("status") != "verifying":
                    return  # cancelled or changed while hashing
                self._record_revision(item_id, found)
                if formats is not None:
                    self.state.update_record(item_id, local_formats=formats)
                self._record_pickle_scan(item_id, item, scan)
                if verify:
                    self._record_second_opinion(item_id, second)
                    self._apply_verification(item_id, result, second)
                else:
                    self._complete_unless_blocked(item_id)
                self.state.save()
        except Exception as exc:  # noqa: BLE001
            logger.exception("background verify failed")
            with self._lock:
                record = self.state.snapshot()["items"].get(item_id) or {}
                if record.get("status") not in {"verifying", "completed"}:
                    return  # cancelled while hashing, or already settled
                # A crashed check proves nothing, so the item must not count as completed.
                detail = f"The checksum check stopped unexpectedly ({exc.__class__.__name__}), so the download was not marked complete."
                self.state.update_record(
                    item_id,
                    status="failed",
                    error=detail,
                    checksum_status="error",
                    checksum_error=detail,
                    auto_retry=False,
                    speed_bps=0,
                )
                self._append_logs(item_id, [detail])
                self._notify_failed(item_id, detail, "checksum_error")
                self._after_terminal()
                self.state.save()

    def _mark_completed(self, item_id: str) -> None:
        record = self.state.snapshot()["items"].get(item_id) or {}
        plan = record.get("update_plan")
        if isinstance(plan, dict) and plan.get("method") == "http":
            fields = {"update_plan": None, "drift": False}
            if plan.get("url"):
                fields["upstream_url"] = plan["url"]
            if str(plan.get("revision") or "").startswith("sha256:"):
                fields["asset_digest"] = plan["revision"]
            self.state.update_record(item_id, **fields)
            self._append_logs(item_id, [f"Updated the release file to {plan.get('url') or plan.get('revision')}."])
        elif isinstance(plan, dict) and plan.get("revision"):
            self.state.update_record(item_id, update_plan=None, resolved_revision=plan["revision"], drift=False)
            self._append_logs(item_id, [f"Updated to revision {plan['revision']}."])
        self.state.update_record(item_id, status="completed", error=None, auto_retry=False, speed_bps=0, eta_seconds=0)
        self._scan_hardware(item_id)
        self._drop_from_queue(item_id)
        self._after_terminal()

    def _scan_hardware(self, item_id: str) -> None:
        """Read the GGUF header of a finished model (first megabyte only) for its quant and size."""
        from app.hardware import scan_local
        from app.planner import is_model

        item = self._item(item_id)
        if item is None or not is_model(item):
            return
        try:
            found = scan_local(item, self.state.base_dir)
        except Exception:  # noqa: BLE001 - a header read never fails a download
            found = None
        if found:
            self.state.update_record(item_id, hardware=found)

    def _apply_verification(self, item_id: str, result: dict, second: dict | None = None) -> None:
        outcome = self._verify_outcome(item_id, result, second)
        if outcome == "retry":
            return
        if outcome == "failed":
            self._after_terminal()
            return
        self._complete_unless_blocked(item_id)

    def _complete_unless_blocked(self, item_id: str) -> None:
        """Mark completed, unless the policy blocks a dangerous pickle that the scan found."""
        record = self.state.snapshot()["items"].get(item_id) or {}
        policy = get_policy(self.state.settings())
        blocks = policy.get("block_pickle") or policy.get("block_unsafe_pickle")
        if record.get("pickle_scan") == "dangerous" and blocks and item_id not in set(policy.get("allow_ids") or []):
            detail = "The pickle scan found code that runs on load, and the policy blocks dangerous pickle files, so this download was not marked complete."
            self.state.update_record(item_id, status="failed", error=detail, policy_blocked="pickle", auto_retry=False, speed_bps=0)
            self._append_logs(item_id, [detail])
            self._notify_failed(item_id, detail, "policy_pickle")
            self._after_terminal()
            return
        self._mark_completed(item_id)

    def _notify_failed(self, item_id: str, detail: str, reason: str) -> None:
        item = self._item(item_id)
        self._notify("item_failed", {"item_id": item_id, "name": (item or {}).get("name") or item_id, "error": detail, "reason": reason})

    def _capture_revision(self, item_id: str, item: dict) -> None:
        self._record_revision(item_id, self._lookup_revision(item, item_id))

    def _lookup_revision(self, item: dict, item_id: str | None = None) -> dict | None:
        token = self.token_getter() if self.token_getter else None
        try:
            return resolve_local_revision(item, self.state.base_dir, self.checksum_fetch, token)
        except Exception as exc:  # noqa: BLE001
            return {"error": str(exc)}

    def _record_revision(self, item_id: str, found: dict | None) -> None:
        if found and found.get("error"):
            self._append_logs(item_id, [f"Revision lookup skipped: {found['error']}"])
            return
        sha = (found or {}).get("sha") or ""
        if sha:
            self.state.update_record(item_id, resolved_revision=sha, revision_source=found.get("source") or "")
            self._append_logs(item_id, [f"Recorded revision {sha}"])

    def _check_checksums(self, item: dict) -> dict:
        """Fetch upstream digests and hash local files. Safe to run without the queue lock."""
        token = self.token_getter() if self.token_getter else None
        fetch = self.checksum_fetch
        if fetch is None:
            from app.checksums import default_fetch as fetch  # noqa: PLC0415
        base = self.state.base_dir
        if not base or not Path(base).is_dir():
            # A dropped share looks like missing files. Say so instead of calling them missing.
            return {"error": "The archive folder could not be reached to check the files.", "local": True, "item": item}
        try:
            return {"report": verify_item(item, base, fetch, token, compute_local=True), "item": item}
        except Exception as exc:  # noqa: BLE001
            return {"error": str(exc), "item": item}

    def _scan_formats(self, item: dict) -> dict | None:
        """Count downloaded files by format so the catalog can say whether pickle files arrived."""
        try:
            return scan_formats(local_path(self.state.base_dir, item))
        except OSError:
            return None

    def _scan_pickles(self, item: dict, formats: dict | None) -> dict | None:
        """Read the opcodes of downloaded pickle files. Skipped when no pickle file arrived."""
        if not formats or not formats.get("pickle") or not self.state.settings().get("scan_pickles", True):
            return None
        try:
            return scan_item(item, self.state.base_dir)
        except Exception as exc:  # noqa: BLE001
            return {"verdict": "error", "files": [], "summary": f"The pickle scan stopped: {exc.__class__.__name__}"}

    def _record_pickle_scan(self, item_id: str, item: dict, found: dict | None) -> None:
        if not found or found.get("verdict") in {None, "none"}:
            return
        verdict = str(found["verdict"])
        detail = str(found.get("summary") or "")[:400]
        self.state.update_record(item_id, pickle_scan=verdict, pickle_scan_detail=detail, pickle_scanned_at=found.get("scanned_at"))
        self._append_logs(item_id, [f"Pickle scan: {detail}"])
        if verdict == "dangerous":
            name = (item or {}).get("name") or item_id
            self._notify("pickle_dangerous", {"item_id": item_id, "name": name, "message": f"Do not load {name}. {detail}"})

    def _run_second_opinion(self, item: dict, result: dict | None) -> dict | None:
        """Run hf cache verify after our own check. Skipped when our check already found a bad file."""
        if self.second_opinion is None or not self.state.settings().get("second_opinion_verify", True):
            return None
        if result and result.get("report") is not None and not checksum_outcome(result["report"])["ok"]:
            return None  # the retry downloads the bad file again, so a second check would only repeat it
        token = self.token_getter() if self.token_getter else None
        try:
            return self.second_opinion(item, self.state.base_dir, token)
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "detail": str(exc)}

    def _record_second_opinion(self, item_id: str, found: dict | None) -> None:
        if not found:
            return
        status = str(found.get("status") or "error")
        detail = str(found.get("detail") or "")
        self.state.update_record(item_id, second_opinion=status, second_opinion_detail=detail)
        if status == "mismatch":
            self._append_logs(item_id, [f"Second check (hf cache verify) found a problem: {detail}"])
            item = self._item(item_id)
            self._notify("check_warning", {"item_id": item_id, "name": (item or {}).get("name") or item_id, "error": detail})
        elif status == "ok":
            self._append_logs(item_id, ["Second check (hf cache verify) agrees."])
        else:
            self._append_logs(item_id, [f"Second check skipped: {detail}"])

    def _verify_download(self, item_id: str, item: dict) -> str:
        """Return ok, retry, or failed. ok means the caller should mark the item completed."""
        return self._verify_outcome(item_id, self._check_checksums(item))

    def _verify_outcome(self, item_id: str, result: dict, second: dict | None = None) -> str:
        if result.get("error") is not None:
            if result.get("local"):
                return self._retry_check(item_id, "error", str(result["error"]), result.get("item"))
            self._append_logs(item_id, [f"Upstream checksum check skipped: {result['error']}"])
            self.state.update_record(item_id, checksum_status="unverified", checksum_error=result["error"])
            return "ok"
        report = result["report"]
        outcome = checksum_outcome(report)
        if outcome["status"] == "mismatch":
            return self._handle_checksum_mismatch(item_id, outcome["mismatches"], result.get("item"))
        if outcome["status"] == "incomplete":
            names = [str(row.get("path") or "") for row in outcome["missing"]]
            shown = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
            detail = f"Files missing from the download: {shown}."
            return self._retry_check(item_id, "incomplete", detail, result.get("item"))
        second_status = str((second or {}).get("status") or "")
        if disagrees(outcome["status"], second_status):
            detail = "The second check (hf cache verify) disagrees with the checksum check: " + str((second or {}).get("detail") or "no detail")
            return self._retry_check(item_id, "disagreement", detail, result.get("item"))
        self.state.update_record(item_id, checksum_status=outcome["status"], checksum_error=None)
        if outcome["status"] == "verified":
            self._append_logs(item_id, ["Upstream checksum verified."])
        else:
            self._append_logs(item_id, ["No upstream checksum was available to compare."])
        return "ok"

    def _retry_check(self, item_id: str, kind: str, detail: str, item: dict | None = None, *, history: list | None = None) -> str:
        """Queue the item again after a failed check, then fail it once the retries are used.

        kind is the final checksum_status: mismatch, incomplete, disagreement or error.
        Only a mismatch deletes files, and the caller does that before this runs.
        """
        settings = self.state.settings()
        record = self.state.snapshot()["items"].get(item_id) or {}
        used = int(record.get("checksum_retries") or 0)
        limit = int(settings.get("checksum_max_retries") or 0)
        extra = {"checksum_mismatch_history": history} if history is not None else {}
        self._append_logs(item_id, [detail])
        if used < limit:
            attempt = used + 1
            self.state.update_record(
                item_id,
                status="queued",
                error=detail,
                checksum_status="retrying",
                checksum_retries=attempt,
                checksum_error=detail,
                auto_retry=False,
                speed_bps=0,
                eta_seconds=None,
                **extra,
            )
            reason = RETRY_WORDS.get(kind, "a failed check")
            self._append_logs(item_id, [f"Re-queued after {reason} ({attempt} of {limit})."])
            queue = self.state.queue()
            if item_id not in queue:
                queue.append(item_id)
                self.state.set_queue(queue)
            return "retry"
        self.state.update_record(
            item_id,
            status="failed",
            error=detail,
            checksum_status=kind,
            checksum_retries=used,
            checksum_error=detail,
            auto_retry=False,
            speed_bps=0,
            **extra,
        )
        self._append_logs(item_id, ["Completion was blocked because the files did not pass the check."])
        self._notify_failed(item_id, detail, "checksum_" + kind)
        return "failed"

    def _remove_bad_files(self, item_id: str, item: dict | None, mismatches: list[dict]) -> None:
        """Delete files that failed the check so the retry downloads them again instead of keeping them."""
        if not item:
            return
        root = local_path(self.state.base_dir, item)
        if root is None:
            return
        for row in mismatches:
            name = str(row.get("path") or "")
            target = local_path(self.state.base_dir, item, name)
            if target is None:
                continue
            try:
                resolved = target.resolve()
                if root.is_dir() and not resolved.is_relative_to(root.resolve()):
                    continue
                if resolved.is_file():
                    os.remove(resolved)
                    self._append_logs(item_id, [f"Removed {name} so it downloads again."])
                if root.is_dir():
                    # hf download keeps a note of finished files here and would skip them otherwise.
                    cache = Path(root) / ".cache" / "huggingface" / "download"
                    for suffix in (".metadata", ".lock"):
                        note = cache / (name + suffix)
                        if note.is_file() and note.resolve().is_relative_to(cache.resolve()):
                            os.remove(note)
            except OSError as exc:
                self._append_logs(item_id, [f"Could not remove {name}: {exc}"])

    def _handle_checksum_mismatch(self, item_id: str, mismatches: list[dict], item: dict | None = None) -> str:
        settings = self.state.settings()
        record = self.state.snapshot()["items"].get(item_id) or {}
        history = list(record.get("checksum_mismatch_history") or [])
        parts = []
        stamp = datetime.now(UTC).replace(microsecond=0).isoformat()
        for row in mismatches:
            expected = str(row.get("sha256") or "").lower()
            actual = str(row.get("local_sha256") or "").lower()
            path = row.get("path") or ""
            parts.append(f"{path}: expected {expected} actual {actual}")
            history.append({"path": path, "expected": expected, "actual": actual, "at": stamp})
        detail = "Checksum mismatch: " + "; ".join(parts)
        if int(record.get("checksum_retries") or 0) < int(settings.get("checksum_max_retries") or 0):
            self._remove_bad_files(item_id, item, mismatches)
        return self._retry_check(item_id, "mismatch", detail, item, history=history)

    def _has_active_work(self) -> bool:
        if self._handles:
            return True
        for item_id in self.state.queue():
            status = (self.state.snapshot()["items"].get(item_id) or {}).get("status")
            if status in {"queued", "downloading", "paused", "verifying"}:
                return True
        return False

    def _after_terminal(self) -> None:
        if not self._saw_work:
            return
        if self._has_active_work():
            self._drain_announced = False
            return
        if self._drain_announced:
            return
        self._drain_announced = True
        self._notify("queue_completed", {"message": "Queue completed. All items finished."})
        for hook in list(self.drain_hooks):
            try:
                hook()
            except Exception:
                logger.exception("queue drain hook failed")

    def _notify(self, event: str, detail: dict) -> None:
        try:
            self.notifications.dispatch(self.state.settings(), event, detail)
        except Exception:
            logger.exception("notification failed")

    def _item(self, item_id: str) -> dict | None:
        return self.catalog.get(item_id, self.custom.items())
