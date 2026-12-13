"""Headless queue drain: `python -m app sync` runs the queue until nothing is left, then exits.

It builds the same app pieces the browser uses but never opens a listener or a browser.
A scheduled task can run it as the signed-in user, so a remembered token still decrypts.
"""

from __future__ import annotations

import time

ACTIVE = {"queued", "downloading", "verifying"}

SCHTASKS_EXAMPLE = (
    'schtasks /Create /TN "Offline AI Archive sync" /SC DAILY /ST 01:00 '
    '/TR "\\"C:\\path\\to\\venv\\Scripts\\python.exe\\" -m app sync --archive \\"\\\\NAS\\share\\AI Models\\" --export-manifest"'
)
# macOS and Linux: one line for crontab -e, as your own user. On macOS, cron may need Full Disk Access
# (System Settings > Privacy & Security) to reach a folder on an external drive or a share under /Volumes.
CRON_EXAMPLE = "0 1 * * * /path/to/venv/bin/python -m app sync --archive '/Volumes/share/AI Models' --export-manifest"
SCHEDULE_HELP = (
    "To run it every night, create the task yourself, as your own user (not SYSTEM or root), "
    "so a remembered Hugging Face token can still be read. The app never creates the task for you.\n"
    "Windows, in a Command Prompt:\n  " + SCHTASKS_EXAMPLE + "\n"
    "macOS or Linux, as a line added with crontab -e:\n  " + CRON_EXAMPLE
)


def _pending(app) -> dict:
    snapshot = app.state.state.snapshot()
    records = snapshot["items"]
    counts = {"queued": 0, "downloading": 0, "verifying": 0, "paused": 0, "retry_wait": 0}
    for item_id in snapshot["queue"]:
        record = records.get(item_id) or {}
        status = record.get("status") or "queued"
        if status in counts:
            counts[status] += 1
        elif status == "failed" and record.get("auto_retry"):
            counts["retry_wait"] += 1
    return counts


def _busy(counts: dict) -> bool:
    return any(counts[key] for key in ("queued", "downloading", "verifying", "retry_wait"))


def status_summary(app) -> dict:
    snapshot = app.state.state.snapshot()
    totals: dict[str, int] = {}
    for record in snapshot["items"].values():
        status = record.get("status") or "unknown"
        totals[status] = totals.get(status, 0) + 1
    return {"archive": app.state.state.base_dir, "queue": _pending(app), "statuses": totals}


def run_sync(
    app, *, no_download: bool = False, export_manifest: bool = False, max_seconds: float | None = None, sleep=time.sleep, poll: float = 1.0
) -> tuple[int, dict]:
    """Drain the queue. Exit code 0 when it drained, 1 when an item failed, 3 when it had to stop early."""
    queue = app.state.queue
    if no_download:
        return 0, {"mode": "status", **status_summary(app)}
    records_before = {key: (value or {}).get("status") for key, value in app.state.state.snapshot()["items"].items()}
    started = time.monotonic()
    stopped = ""
    while True:
        queue.tick()
        counts = _pending(app)
        if not _busy(counts):
            break
        if queue.disk_hold and not counts["downloading"] and not counts["verifying"]:
            stopped = queue.disk_message or "The archive is low on space, so the queue is on hold."
            break
        if not queue._window_open() and not counts["downloading"] and not counts["verifying"]:
            stopped = "The download window is closed now. Run sync again inside the window, or change it in Settings."
            break
        if max_seconds is not None and time.monotonic() - started > max_seconds:
            stopped = "Stopped at the time limit. Anything unfinished stays queued for next time."
            break
        sleep(poll)
    app.state.state.save()
    after = app.state.state.snapshot()["items"]
    failed = sorted(key for key, value in after.items() if (value or {}).get("status") == "failed" and records_before.get(key) != "failed")
    completed = sorted(key for key, value in after.items() if (value or {}).get("status") == "completed" and records_before.get(key) != "completed")
    report = {"mode": "sync", "completed": completed, "failed": failed, "stopped": stopped, **status_summary(app)}
    if export_manifest and not stopped:
        from app.autosync import export_and_sign

        items = app.state.catalog.all_items(app.state.custom.items())
        try:
            exported = export_and_sign(app.state.state, items, app.state.config.data_dir)
            report["manifest"] = {"items": len(exported.get("items") or []), "signing": (exported.get("signing") or {}).get("status", "")}
        except OSError as exc:
            report["manifest_error"] = str(exc)
    if stopped:
        return 3, report
    return (1 if failed or report.get("manifest_error") else 0), report
