"""Starting the app from an icon: no console window, one copy at a time, and problems shown on screen.

The Windows app a user double-clicks is built without a console window, so Python gives it no
stdout or stderr. Here its output goes to a log file in the data folder, the tools it runs stay
windowless too, and a problem that stops it from starting is shown in a message box instead of
being lost. The Mac app in ~/Applications uses the same alert and the same port check.
"""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
from pathlib import Path

APP_ID = "offline-ai-archive"
TITLE = "Offline AI Archive"
LOG_NAME = "offline-ai-archive.log"
LOG_MAX_BYTES = 5 * 1024 * 1024
CREATE_NO_WINDOW = 0x08000000
INSTANCE_MUTEX = "OfflineAIArchive"

_windowless = False
_mutex_handle = None


def _data_dir_argument(argv: list[str]) -> str | None:
    for index, arg in enumerate(argv):
        if arg == "--data-dir" and index + 1 < len(argv):
            return argv[index + 1]
        if arg.startswith("--data-dir="):
            return arg.split("=", 1)[1]
    return None


def open_log(folder: Path) -> Path | None:
    """Send stdout and stderr to a log file. Returns its path, or None when it cannot be written."""
    path = Path(folder) / LOG_NAME
    try:
        if path.is_file() and path.stat().st_size > LOG_MAX_BYTES:
            os.replace(path, path.with_name(LOG_NAME + ".1"))
    except OSError:
        pass  # another copy has it open
    try:
        stream = path.open("a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        stream, path = open(os.devnull, "w", encoding="utf-8"), None  # noqa: SIM115 - lives as long as the app
    sys.stdout = sys.stderr = stream
    return path


def hide_child_windows() -> None:
    """Without a console of its own, every git, hf or pip the app runs would open a window. Keep them hidden."""
    original = subprocess.Popen.__init__

    def quiet(self, *args, **kwargs):
        if not kwargs.get("creationflags"):
            kwargs["creationflags"] = CREATE_NO_WINDOW
        original(self, *args, **kwargs)

    subprocess.Popen.__init__ = quiet  # type: ignore[method-assign]


def alert(text: str) -> bool:
    """Show a problem on screen when there is no terminal to print it in. True when something was shown."""
    if sys.platform == "win32" and _windowless:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x30 | 0x10000)  # warning icon, bring to front
        return True
    if sys.platform == "darwin" and not (sys.stderr and sys.stderr.isatty()):
        script = ["on run argv", "display alert (item 1 of argv) message (item 2 of argv) giving up after 120", "end run"]
        argv = ["/usr/bin/osascript", *(part for line in script for part in ("-e", line)), TITLE, text]
        try:
            subprocess.run(argv, check=False, capture_output=True, timeout=130)  # noqa: S603
        except (OSError, subprocess.TimeoutExpired):
            return False
        return True
    return False


def _create_mutex(name: str):
    import ctypes

    return ctypes.windll.kernel32.CreateMutexW(None, True, name)


def hold_instance_mutex(name: str = INSTANCE_MUTEX) -> bool:
    """Create a named mutex that lasts until this process exits. True when this process holds it."""
    global _mutex_handle
    if sys.platform != "win32":
        return False
    if _mutex_handle:
        return True
    handle = _create_mutex(name)
    if not handle:
        return False
    _mutex_handle = handle
    return True


def run(argv: list[str]) -> int:
    """Entry point of both Windows programs: the windowed app and the offline-ai-archive command."""
    global _windowless
    from app.cli import _data_dir, main

    if sys.stdout is not None and sys.stderr is not None:
        return main(argv)
    _windowless = True
    log = open_log(_data_dir(_data_dir_argument(argv)))
    hide_child_windows()
    try:
        return main(argv or [])
    except Exception:
        import traceback

        traceback.print_exc()
        if not argv:  # someone double-clicked it; a scheduled command must never wait on a message box
            alert("The app stopped because of a problem." + (f" Details are in {log}" if log else ""))
        return 1


def port_owner(host: str, port: int) -> tuple[str, str]:
    """What answers on the app's port: ("free", ""), ("app", its version) or ("other", "").

    The version is empty for 9.0.1 and older, which did not say.
    """
    target = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host.strip("[]")  # noqa: S104  # nosec B104
    probe = http.client.HTTPConnection(target, port, timeout=1)
    try:
        probe.connect()
    except OSError:
        return "free", ""
    finally:
        probe.close()

    def get(path: str) -> str:
        connection = http.client.HTTPConnection(target, port, timeout=5)
        try:
            connection.request("GET", path)
            return connection.getresponse().read(65536).decode("utf-8", errors="replace")
        finally:
            connection.close()

    try:
        try:
            health = json.loads(get("/api/health"))
        except ValueError:
            return "other", ""
        if isinstance(health, dict) and health.get("app") == APP_ID:
            return "app", str(health.get("version") or "")
        if health == {"ok": True} and f"<title>{TITLE}</title>" in get("/"):
            return "app", ""
    except (OSError, http.client.HTTPException):
        pass
    return "other", ""
