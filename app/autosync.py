"""Refresh the signed manifest when the queue finishes, and mirror on a schedule.

Both are off by default. The scheduled mirror never starts while a download is running,
never starts on a manifest without a valid signature from this computer's key, and like
Mirror now it deletes nothing on the target. A target that is offline is recorded as the
last error and tried again at the next interval.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from app.mirror import MirrorError
from app.util import atomic_write_json

logger = logging.getLogger(__name__)
POLL_SECONDS = 60.0
STATUS_FILE = "mirror_schedule.json"


def _iso(stamp: float | None) -> str | None:
    if not stamp:
        return None
    return datetime.fromtimestamp(stamp, UTC).replace(microsecond=0).isoformat()


HASH_CACHE_NAME = "hash_cache.json"


def export_and_sign(state, items: list[dict], data_dir, progress=None, cancel=None, full: bool = False) -> dict:
    """Write manifest v5 and sign it. Shared by the button, the background job and the queue-drain hook.

    Digests of files whose size and modification time are unchanged come from the hash cache
    in the data folder, unless ``full`` asks to read every file again.
    """
    from app.manifest import HashCache, export_manifest
    from app.policy import get_policy, is_active, policy_manifest_entry
    from app.signing import SigningUnavailable, sign_archive

    records = state.snapshot()["items"]
    policy = get_policy(state.settings())
    cache = HashCache(None if full else Path(data_dir) / HASH_CACHE_NAME)
    if full:
        cache.path = Path(data_dir) / HASH_CACHE_NAME  # read nothing old, but keep the fresh digests
    payload = export_manifest(
        state.base_dir, items, records, policy_manifest_entry(policy) if is_active(policy) else None, cache=cache, progress=progress, cancel=cancel
    )
    payload["hash_cache"] = {"reused": cache.hits, "read": cache.misses}
    try:
        signing = sign_archive(state.base_dir, data_dir)
    except SigningUnavailable as exc:
        signing = {"status": "unavailable", "message": str(exc)}
    except OSError as exc:
        signing = {"status": "error", "message": f"Could not sign the manifest: {exc}"}
    return {**payload, "signing": signing}


class AutoSync:
    def __init__(self, state, item_lookup, mirror, data_dir, clock=time.time):
        self.state = state
        self.item_lookup = item_lookup
        self.mirror = mirror
        self.data_dir = Path(data_dir)
        self.clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._export_lock = threading.Lock()
        self._status = self._load()

    # Settings

    def interval_hours(self) -> int:
        try:
            return max(0, int(self.state.settings().get("mirror_interval_hours") or 0))
        except (TypeError, ValueError):
            return 0

    def target(self) -> str:
        return str(self.state.settings().get("mirror_target") or "").strip()

    def auto_export(self) -> bool:
        return bool(self.state.settings().get("auto_export_manifest"))

    # Status

    def _load(self) -> dict:
        base = {"last_run": None, "last_result": "", "last_error": "", "last_export": None, "last_export_result": ""}
        try:
            stored = json.loads((self.data_dir / STATUS_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return base
        if isinstance(stored, dict):
            base.update({key: stored.get(key, value) for key, value in base.items()})
        return base

    def _save(self) -> None:
        try:
            atomic_write_json(self.data_dir / STATUS_FILE, self._status)
        except OSError:
            logger.exception("could not save the mirror schedule status")

    def next_run(self) -> float | None:
        hours = self.interval_hours()
        if hours <= 0 or not self.target():
            return None
        last = self._status.get("last_run")
        if not last:
            return self.clock()
        return float(last) + hours * 3600

    def status(self) -> dict:
        return {
            "enabled": self.interval_hours() > 0 and bool(self.target()),
            "interval_hours": self.interval_hours(),
            "target": self.target(),
            "auto_export_manifest": self.auto_export(),
            "next_run": _iso(self.next_run()),
            "last_run": _iso(self._status.get("last_run")),
            "last_result": self._status.get("last_result") or "",
            "last_error": self._status.get("last_error") or "",
            "last_export": _iso(self._status.get("last_export")),
            "last_export_result": self._status.get("last_export_result") or "",
        }

    # Queue drain

    def on_queue_drained(self) -> None:
        if not self.auto_export() or not self.state.chosen:
            return
        threading.Thread(target=self.export_now, name="archive-auto-export", daemon=True).start()

    def export_now(self) -> dict | None:
        if not self._export_lock.acquire(blocking=False):
            return None
        try:
            result = export_and_sign(self.state, self.item_lookup(), self.data_dir)
            signing = (result.get("signing") or {}).get("status") or ""
            self._status.update(last_export=self.clock(), last_export_result=f"Manifest refreshed, signing {signing}.")
            return result
        except OSError as exc:
            self._status.update(last_export=self.clock(), last_export_result=f"Could not write the manifest: {exc}")
            return None
        finally:
            self._save()
            self._export_lock.release()

    # Scheduled mirror

    def _downloading(self) -> bool:
        return any(record.get("status") == "downloading" for record in self.state.snapshot()["items"].values())

    def tick(self) -> dict | None:
        nxt = self.next_run()
        if nxt is None or self.clock() < nxt:
            return None
        if self._downloading():
            return None  # try again at the next poll, once nothing is downloading
        if (self.mirror.status() or {}).get("status") == "running":
            return None
        self._status["last_run"] = self.clock()
        try:
            started = self.mirror.start(self.state.base_dir, self.target(), require_signed=True)
            self._status.update(last_result="Started a scheduled mirror copy.", last_error="")
        except MirrorError as exc:
            started = None
            self._status.update(last_result="Not started.", last_error=str(exc))
        except OSError as exc:
            started = None
            self._status.update(last_result="Not started.", last_error=f"The mirror folder could not be reached: {exc}")
        self._save()
        return started

    def start_background(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="archive-mirror-schedule", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(POLL_SECONDS):
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                logger.exception("mirror schedule failed")


class ManifestJob:
    """Manifest export in the background, so a large archive never ties up a web request."""

    def __init__(self, state, item_lookup, data_dir):
        from app.dedupe import BackgroundJob

        self.state = state
        self.item_lookup = item_lookup
        self.data_dir = Path(data_dir)
        self.job = BackgroundJob(data_dir)
        self.job.name = "manifest-export"

    def status(self) -> dict:
        return self.job.status()

    def cancel(self) -> dict:
        return self.job.cancel()

    def start(self, full: bool = False, background: bool = True) -> dict:
        from app.manifest import plan_export

        items = self.item_lookup()
        planned = plan_export(self.state.base_dir, items, self.state.snapshot()["items"])
        job = self.job

        def progress(path: str, size: int) -> None:
            if size:
                job._bump("files_done")
                job._bump("bytes_done", size)
            else:
                job._set(current=path)

        def work() -> dict:
            result = export_and_sign(self.state, items, self.data_dir, progress=progress, cancel=job._cancel, full=full)
            signing = result.get("signing") or {}
            return {
                "item_count": result.get("item_count", 0),
                "file_count": result.get("file_count", 0),
                "signing": signing,
                "hash_cache": result.get("hash_cache") or {},
                "status": "done" if signing.get("status") == "signed" else "done_with_errors",
                "message": "" if signing.get("status") == "signed" else str(signing.get("message") or "The manifest was written but not signed."),
            }

        return job._launch({"files_done": 0, "bytes_done": 0, "full": full, **planned}, work, background)
