"""Check every archived repo and download newer files when Update is pressed.

The job walks catalog and custom items that are already in the archive, asks each
upstream for its current revision, and queues only the files that changed. Downloads
use the same queue as a normal pull, so they resume after a drop and are verified
the usual way. Pinned items are reported and left alone. Nothing is deleted.

A lookup that fails is counted as failed, never as up to date. An update that does not fit
on the drive is held back and named, unless the caller says to queue it anyway.
"""

from __future__ import annotations

import logging
from pathlib import Path

from app.catalog import DONE_STATUSES
from app.dedupe import BackgroundJob, JobBusy
from app.queue_manager import QueueError, SpaceRequired
from app.revisions import baseline_revision
from app.upstream_diff import NotComparable, diff_item, update_plan
from app.util import atomic_write_json, read_json

logger = logging.getLogger(__name__)

STATUS_NAME = "repo_refresh.json"
COMPARABLE = frozenset({"hf_snapshot", "hf_files", "git", "http", "docker"})


def _archived(record: dict) -> bool:
    return record.get("status") in DONE_STATUSES or bool(record.get("on_nas"))


def _pinned(item: dict, record: dict) -> bool:
    return bool((record.get("pinned_revision") or item.get("pinned_revision") or "").strip())


class RepoRefresh(BackgroundJob):
    name = "repo-refresh"

    def __init__(self, catalog, state, custom, queue, fetch, token_getter, data_dir):
        super().__init__(data_dir)
        self.catalog = catalog
        self.archive = state
        self.custom = custom
        self.queue = queue
        self.fetch = fetch
        self.token_getter = token_getter
        self.path = Path(data_dir) / STATUS_NAME

    def last(self) -> dict:
        stored = read_json(self.path) or {}
        return stored if isinstance(stored, dict) else {"status": "idle"}

    def status(self) -> dict:
        current = super().status()
        if current.get("status") in {None, "idle"}:
            last = self.last()
            if last.get("status") not in {None, "idle"}:
                return last
        return current

    def start(self, *, download: bool = True, confirm_space: bool = False, background: bool = True) -> dict:
        if not self.archive.chosen:
            raise QueueError("Choose an archive folder first.")
        if not self.archive.writable:
            raise QueueError(f"{self.archive.hold_reason()}, so nothing was updated.")

        def work() -> dict:
            return self._run(download=download, confirm_space=confirm_space)

        try:
            return self._launch(
                {"checked": 0, "total": 0, "updated": 0, "queued": [], "unchanged": 0, "skipped": [], "held_for_space": [], "download": download},
                work,
                background,
            )
        except JobBusy:
            raise

    def run_now(self, *, download: bool = True, confirm_space: bool = False) -> dict:
        """Run to completion on this thread. Used by the CLI and the daily refresh."""
        self.start(download=download, confirm_space=confirm_space, background=False)
        self.wait()
        return self.status()

    def _waiting_bytes(self, planned: dict[str, int]) -> int:
        """Space the updates queued earlier in this run will still take."""
        records = self.archive.snapshot()["items"] if planned else {}
        return sum(size for item_id, size in planned.items() if (records.get(item_id) or {}).get("status") not in DONE_STATUSES)

    def _items(self) -> list[dict]:
        return list(self.catalog.all_items(self.custom.items()))

    def _run(self, *, download: bool, confirm_space: bool) -> dict:
        records = self.archive.snapshot()["items"]
        items = [item for item in self._items() if _archived(records.get(item["id"]) or {})]
        self._set(total=len(items), checked=0, updated=0, unchanged=0, queued=[], skipped=[], held_for_space=[], current="")
        token = self.token_getter() if self.token_getter else None
        queued: list[str] = []
        skipped: list[dict] = []
        held: list[str] = []
        planned_bytes: dict[str, int] = {}
        updated = 0
        unchanged = 0
        compared = 0
        failed = 0
        for item in items:
            if self._cancel.is_set():
                raise InterruptedError
            item_id = item["id"]
            self._set(current=item.get("name") or item_id)
            record = self.archive.snapshot()["items"].get(item_id) or {}
            method = item.get("method") or ""
            if method not in COMPARABLE:
                skipped.append({"id": item_id, "reason": "This item has no upstream revision to compare."})
                self._bump("checked")
                continue
            if _pinned(item, record):
                skipped.append({"id": item_id, "reason": "Pinned to a revision, so it was left alone."})
                self._bump("checked")
                continue
            if record.get("status") in {"downloading", "verifying", "queued"}:
                skipped.append({"id": item_id, "reason": "Already in the queue."})
                self._bump("checked")
                continue
            try:
                diff = diff_item(item, record, self.archive.base_dir, self.fetch, token)
            except NotComparable as exc:
                skipped.append({"id": item_id, "reason": str(exc)})
                self._bump("checked")
                continue
            except Exception as exc:  # noqa: BLE001 - one bad repo must not stop the rest
                logger.warning("repo refresh could not check %s: %s", item_id, exc)
                failed += 1
                self._error(item_id, str(exc) or type(exc).__name__)
                self._bump("checked")
                continue
            compared += 1
            baseline = diff.get("baseline_revision") or baseline_revision(item, record)
            latest = diff.get("latest_revision") or ""
            self.archive.update_record(item_id, upstream_revision=latest, drift=bool(baseline) and baseline != latest)
            plan = update_plan(diff)
            needs = plan.get("fetch") if plan.get("method") else bool(plan.get("include"))
            if not needs and (not baseline or baseline == latest):
                unchanged += 1
                self._set(unchanged=unchanged)
                self._bump("checked")
                continue
            updated += 1
            self._set(updated=updated)
            if download:
                try:
                    waiting = self._waiting_bytes(planned_bytes)
                    result = self.queue.apply_update(item_id, plan, confirm_space=confirm_space, reserved=waiting)
                    if result.get("queued"):
                        queued.extend(result["queued"])
                        planned_bytes[item_id] = int(plan.get("bytes") or 0)
                    elif result.get("skipped"):
                        skipped.append({"id": item_id, "reason": _skip_reason(result["skipped"][0])})
                    elif result.get("message"):
                        skipped.append({"id": item_id, "reason": result["message"]})
                except SpaceRequired as exc:
                    held.append(item_id)
                    self._set(held_for_space=list(held))
                    skipped.append({"id": item_id, "reason": exc.preflight.get("message") or "Not enough free space."})
                except QueueError as exc:
                    skipped.append({"id": item_id, "reason": exc.message})
            self._bump("checked")
        self.archive.save()
        summary = {
            "checked": len(items),
            "total": len(items),
            "updated": updated,
            "unchanged": unchanged,
            "queued": queued,
            "skipped": skipped[:200],
            "held_for_space": held,
            "compared": compared,
            "failed": failed,
            "errors": self.status().get("errors") or [],
            "download": download,
            "message": _message(len(items), updated, queued, download, failed, len(held)),
        }
        try:
            atomic_write_json(self.path, {**summary, "status": "done_with_errors" if failed else "done"})
        except OSError:
            logger.exception("could not save the repo refresh status")
        return summary


def _skip_reason(row: dict) -> str:
    detail = row.get("detail") or []
    text = "; ".join(str(part) for part in (detail if isinstance(detail, list) else [detail]) if part)
    if row.get("reason") == "policy":
        return f"Not queued because of your download rules{': ' + text if text else '.'}"
    return text or str(row.get("reason") or "Not queued.")


def _message(checked: int, updated: int, queued: list[str], download: bool, failed: int = 0, held: int = 0) -> str:
    if checked == 0:
        return "No archived repos to check yet."
    if failed >= checked:
        return f"Could not check any of the {checked} archived repo(s). Check the internet connection, then try again."
    parts = [f"Checked {checked - failed} archived repo(s)."]
    if failed:
        parts.append(f"Could not check {failed}, so newer files there may be missing.")
    if updated and not download:
        parts.append(f"{updated} have a newer revision.")
    elif updated:
        if queued:
            parts.append(f"Queued updates for {len(queued)} item(s).")
        if held:
            parts.append(f"Held {held} back because free space is short.")
        if not queued and not held:
            parts.append(f"{updated} changed, but nothing new was queued.")
    elif not failed:
        parts.append("Everything already matches upstream.")
    return " ".join(parts)
