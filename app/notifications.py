"""Desktop notifications, webhook posts, and post-queue hooks.

Desktop alerts are best-effort and become a no-op when the machine is headless
or the notifier command is missing. Shutdown runs only when the queue hook is
shutdown_when_done and the queue tab arming checkbox is on. Tests set
AI_ARCHIVE_NO_DEFAULT_APP and the default runner refuses to power off the machine.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from datetime import UTC, datetime
from urllib.error import URLError
from urllib.request import Request, urlopen

HOOKS = {"none", "webhook_only", "custom_command", "shutdown_when_done"}


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _plain(value: str) -> str:
    return " ".join(str(value or "").replace("\r", " ").replace("\n", " ").split())


def _headless() -> bool:
    if sys.platform == "darwin" or sys.platform == "win32":
        return False
    return not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY")


def desktop_argv(title: str, body: str) -> list[str] | None:
    safe_title = _plain(title) or "Offline AI Archive"
    safe_body = _plain(body) or "Archive queue update."
    if sys.platform == "darwin":
        script = 'display notification "' + safe_body.replace('"', "'") + '" with title "' + safe_title.replace('"', "'") + '"'
        return ["osascript", "-e", script]
    if sys.platform == "win32":
        title_ps = safe_title.replace("'", "''")
        body_ps = safe_body.replace("'", "''")
        command = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "Add-Type -AssemblyName System.Drawing; "
            "$n = New-Object System.Windows.Forms.NotifyIcon; "
            "$n.Icon = [System.Drawing.SystemIcons]::Information; "
            "$n.Visible = $true; "
            f"$n.ShowBalloonTip(5000, '{title_ps}', '{body_ps}', 'Info')"
        )
        return ["powershell", "-NoProfile", "-Command", command]
    if _headless():
        return None
    return ["notify-send", safe_title, safe_body]


def shutdown_argv() -> list[str]:
    if sys.platform == "win32":
        return ["shutdown", "/s", "/t", "120", "/c", "Offline AI Archive queue finished"]
    if sys.platform == "darwin":
        return ["osascript", "-e", 'tell application "System Events" to shut down']
    return ["shutdown", "-h", "+2"]


def _is_shutdown(argv: list[str]) -> bool:
    if not argv:
        return False
    if argv[0] == "shutdown":
        return True
    text = " ".join(argv).lower()
    return "shut down" in text


def default_runner(argv: list[str]) -> int:
    if not argv:
        return 0
    if _is_shutdown(argv) and os.environ.get("AI_ARCHIVE_NO_DEFAULT_APP") == "1":
        return 0
    if argv[0] == "notify-send" and _headless():
        return 0
    try:
        subprocess.run(argv, check=False, timeout=20, capture_output=True)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired):
        return 1
    return 0


def default_poster(url: str, payload: dict) -> int:
    body = json.dumps(payload).encode("utf-8")
    request = Request(  # noqa: S310 - the webhook URL is checked to be http(s)
        url,
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": "offline-ai-archive/1.0"},
        method="POST",
    )
    with urlopen(request, timeout=8) as response:  # noqa: S310  # nosec B310
        return int(getattr(response, "status", 200) or 200)


def command_argv(command: str) -> list[str]:
    text = (command or "").strip()
    if not text or "\n" in text or "\r" in text or "\x00" in text:
        return []
    posix = os.name != "nt"
    try:
        argv = shlex.split(text, posix=posix)
    except ValueError:
        return []
    return [part for part in argv if part]


class NotificationCenter:
    def __init__(self, runner=None, poster=None):
        self.runner = runner or default_runner
        self.poster = poster or default_poster
        self.events: list[dict] = []

    def dispatch(self, settings: dict, event: str, detail: dict | None = None, run_hook: bool | None = None) -> dict:
        detail = dict(detail or {})
        settings = settings or {}
        if run_hook is None:
            run_hook = event == "queue_completed"
        title, body = _copy(event, detail)
        payload = {
            "event": event,
            "title": title,
            "message": body,
            "item_id": detail.get("item_id"),
            "error": detail.get("error"),
            "free_bytes": detail.get("free_bytes"),
            "sent_at": _now(),
        }
        if detail.get("names"):
            payload["names"] = [str(name) for name in detail["names"]]
        result: dict = {"event": event, "payload": payload}
        if settings.get("desktop_notifications", True):
            result["desktop"] = self._desktop(title, body)
        else:
            result["desktop"] = {"ok": True, "sent": False, "skipped": True, "reason": "desktop notifications are off"}
        webhook = (settings.get("webhook_url") or "").strip()
        if webhook:
            result["webhook"] = self._webhook(webhook, payload)
        else:
            result["webhook"] = {"ok": True, "sent": False, "skipped": True, "reason": "no webhook url"}
        if run_hook:
            result["hook"] = self._hook(settings, payload)
        else:
            result["hook"] = {"ran": False, "hook": settings.get("post_queue_hook") or "none"}
        result["summary"] = summarize(result)
        self.events.append({"event": event, "summary": result["summary"]})
        return result

    def _desktop(self, title: str, body: str) -> dict:
        argv = desktop_argv(title, body)
        if not argv:
            return {"ok": True, "sent": False, "skipped": True, "reason": "headless"}
        try:
            code = self.runner(argv)
        except Exception as exc:  # noqa: BLE001
            return {"ok": True, "sent": False, "skipped": True, "reason": str(exc)}
        if code != 0:
            return {"ok": True, "sent": False, "skipped": True, "reason": "notifier unavailable"}
        return {"ok": True, "sent": True, "skipped": False, "argv": argv[:1]}

    def _webhook(self, url: str, payload: dict) -> dict:
        if not url.startswith(("http://", "https://")):
            return {"ok": False, "sent": False, "skipped": True, "reason": "webhook url must be http or https"}
        try:
            status = self.poster(url, payload)
        except (OSError, URLError, ValueError, TimeoutError) as exc:
            return {"ok": False, "sent": False, "skipped": False, "reason": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "sent": False, "skipped": False, "reason": str(exc)}
        return {"ok": True, "sent": True, "status": status}

    def _hook(self, settings: dict, payload: dict) -> dict:
        hook = settings.get("post_queue_hook") or "none"
        if hook not in HOOKS:
            hook = "none"
        if hook == "none":
            return {"ran": False, "hook": "none"}
        if hook == "webhook_only":
            if (settings.get("webhook_url") or "").strip():
                return {"ran": True, "hook": "webhook_only"}
            return {"ran": False, "hook": "webhook_only", "reason": "webhook_only is set but no webhook url is saved"}
        if hook == "custom_command":
            if not settings.get("post_queue_command_enabled"):
                return {"ran": False, "hook": "custom_command", "reason": "custom command is off"}
            argv = command_argv(settings.get("post_queue_command") or "")
            if not argv:
                return {"ran": False, "hook": "custom_command", "reason": "custom command is empty"}
            try:
                self.runner(list(argv))
            except Exception as exc:  # noqa: BLE001
                return {"ran": False, "hook": "custom_command", "reason": str(exc)}
            return {"ran": True, "hook": "custom_command", "argv": argv}
        if hook == "shutdown_when_done":
            if not settings.get("shutdown_armed"):
                return {"ran": False, "hook": "shutdown_when_done", "reason": "shutdown is not armed"}
            argv = shutdown_argv()
            try:
                self.runner(list(argv))
            except Exception as exc:  # noqa: BLE001
                return {"ran": False, "hook": "shutdown_when_done", "reason": str(exc)}
            return {"ran": True, "hook": "shutdown_when_done", "argv": argv}
        return {"ran": False, "hook": hook}


def _copy(event: str, detail: dict) -> tuple[str, str]:
    if event == "test":
        return "Offline AI Archive", detail.get("message") or "Test notification from Offline AI Archive."
    if event == "queue_completed":
        return "Offline AI Archive", detail.get("message") or "Queue completed. All items finished."
    if event == "disk_hold":
        return "Offline AI Archive", detail.get("message") or "Free space in the archive folder is low. The queue is paused."
    if event == "item_failed":
        name = detail.get("name") or detail.get("item_id") or "item"
        error = detail.get("error") or "The download failed."
        return "Offline AI Archive", f"Permanent failure for {name}: {error}"
    if event == "check_warning":
        name = detail.get("name") or detail.get("item_id") or "item"
        return "Offline AI Archive", f"The two checksum checks disagree for {name}. Look at it before you rely on it."
    if event == "scrub_mismatch":
        name = detail.get("name") or detail.get("item_id") or "item"
        what = "is missing" if detail.get("result") == "missing" else "no longer matches its recorded hash"
        return "Offline AI Archive", f"Archive check: a file in {name} {what} ({detail.get('path') or 'unknown file'}). Nothing was deleted or downloaded."
    if event == "upstream_changed":
        names = [str(name) for name in detail.get("names") or []]
        count = int(detail.get("count") or len(names) or 1)
        if count == 1:
            label = names[0] if names else "1 item"
            return "Offline AI Archive", f"Upstream changed for {label}. Your archived copy is older than the source."
        shown = ", ".join(names[:3])
        more = f" and {count - 3} more" if count > 3 else ""
        return "Offline AI Archive", f"Upstream changed for {count} items: {shown}{more}. Your archived copies are older than the source."
    if event == "updates_available":
        names = [str(name) for name in detail.get("names") or []]
        count = int(detail.get("count") or len(names) or 1)
        if count == 1:
            label = names[0] if names else "1 new item"
            return "Offline AI Archive", f"New in the catalog check: {label}. Open Check for Updates to add it. Nothing was downloaded."
        shown = ", ".join(names[:3])
        more = f" and {count - 3} more" if count > 3 else ""
        return "Offline AI Archive", f"{count} new models or releases found: {shown}{more}. Open Check for Updates to add them. Nothing was downloaded."
    return "Offline AI Archive", detail.get("message") or event


def summarize(result: dict) -> str:
    parts = []
    desktop = result.get("desktop") or {}
    webhook = result.get("webhook") or {}
    hook = result.get("hook") or {}
    if desktop.get("sent"):
        parts.append("Desktop notification sent.")
    elif desktop.get("skipped"):
        reason = desktop.get("reason") or "unavailable"
        parts.append(f"Desktop notification skipped ({reason}).")
    if webhook.get("sent"):
        parts.append("Webhook posted.")
    elif result.get("event") == "test" and webhook.get("skipped"):
        parts.append("Webhook skipped.")
    if hook.get("ran"):
        parts.append("Post-queue hook ran.")
    elif hook.get("reason") and result.get("event") == "queue_completed":
        parts.append(str(hook["reason"]))
    return " ".join(parts) or "Notification finished."
