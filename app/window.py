"""Native desktop window for the local web UI.

Double-clicking the Windows or Mac app opens this window. The same server still
answers in a normal browser. Docker, headless machines, and --browser / --no-window
skip the window. If the native window cannot start, the app opens the browser.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import webbrowser
from typing import Any

TITLE = "Offline AI Archive"

_lock = threading.Lock()
_window: Any = None
_server = None
_tray_icon = None
_keep_running = False
_shutting_down = False


def headless(env: dict | None = None, platform: str | None = None) -> bool:
    env = os.environ if env is None else env
    platform = platform or sys.platform
    if os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv"):
        return True
    if platform.startswith("linux") and not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        return True
    return False


def webview_available() -> bool:
    try:
        import webview  # noqa: F401
    except Exception:  # noqa: BLE001 - a missing GUI toolkit means no native window
        return False
    return True


def ui_mode(args, env: dict | None = None) -> str:
    """Return window, browser, or none."""
    env = os.environ if env is None else env
    if getattr(args, "browser", False) or env.get("AI_ARCHIVE_BROWSER") == "1":
        return "browser"
    if getattr(args, "no_window", False) or getattr(args, "no_browser", False) or env.get("AI_ARCHIVE_NO_WINDOW") == "1":
        return "none"
    if env.get("AI_ARCHIVE_OPEN_BROWSER") == "0":
        return "none"
    if headless(env):
        return "none"
    if webview_available():
        return "window"
    return "browser"


def native_handle() -> int | None:
    """The native window handle, when the desktop window is open."""
    window = _window
    if window is None:
        return None
    native = getattr(window, "native", None)
    handle = getattr(native, "Handle", None) or getattr(native, "handle", None)
    try:
        return int(handle) if handle else None
    except (TypeError, ValueError):
        return None


def focus_window() -> bool:
    """Bring the desktop window forward. False when no window is open."""
    window = _window
    if window is None:
        return False
    try:
        window.show()
        window.restore()
    except Exception:  # noqa: BLE001
        restored = False
    else:
        restored = True
    handle = native_handle()
    if handle and sys.platform == "win32":
        try:
            import ctypes

            user32 = ctypes.windll.user32
            user32.ShowWindow(handle, 9)  # SW_RESTORE
            user32.SetForegroundWindow(handle)
        except Exception:  # noqa: BLE001
            restored = restored or False
    return True


def request_show(host: str, port: int) -> bool:
    """Ask the running copy to show its window. Used by a second start."""
    import http.client
    import json

    target = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host.strip("[]")  # noqa: S104  # nosec B104
    connection = http.client.HTTPConnection(target, port, timeout=3)
    try:
        connection.request("POST", "/api/app/show")
        response = connection.getresponse()
        payload = json.loads(response.read().decode("utf-8", errors="replace") or "{}")
        return response.status == 200 and bool(payload.get("ok"))
    except (OSError, ValueError):
        return False
    finally:
        connection.close()


def open_in_browser(url: str) -> None:
    webbrowser.open(url)


def _wait_until_up(host: str, port: int, timeout: float = 20.0) -> bool:
    import http.client

    target = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host.strip("[]")  # noqa: S104  # nosec B104
    deadline = time.time() + timeout
    while time.time() < deadline:
        connection = http.client.HTTPConnection(target, port, timeout=1)
        try:
            connection.request("GET", "/api/health")
            if connection.getresponse().status == 200:
                return True
        except OSError:
            time.sleep(0.1)
        finally:
            connection.close()
    return False


def _stop_server() -> None:
    server = _server
    if server is not None:
        server.should_exit = True


def _stop_tray() -> None:
    icon = _tray_icon
    stop = getattr(icon, "stop", None)
    if callable(stop):
        try:
            stop()
        except Exception:  # noqa: BLE001
            return


def reset_runtime_state() -> None:
    """Clear process-wide window state. Used when a window session ends and in tests."""
    global _window, _server, _tray_icon, _keep_running, _shutting_down
    with _lock:
        _window = None
        _server = None
        _tray_icon = None
        _keep_running = False
        _shutting_down = False


def request_shutdown(*, destroy_window: bool = True) -> None:
    """Stop the tray icon, the HTTP server, and optionally destroy the native window."""
    global _keep_running, _shutting_down
    with _lock:
        already = _shutting_down
        _keep_running = False
        _shutting_down = True
        window = _window
    _stop_server()
    _stop_tray()
    if destroy_window and not already and window is not None:
        try:
            window.destroy()
        except Exception:  # noqa: BLE001
            return


def _on_closing():
    """Closing the desktop window ends the whole app, including the server and tray icon."""
    request_shutdown(destroy_window=False)
    return True


def run_window(app, host: str, port: int, url: str, tray_icon=None) -> bool:
    """Show the native window. False when the window could not start."""
    global _window, _server, _tray_icon, _keep_running, _shutting_down
    try:
        import uvicorn
        import webview
    except Exception:  # noqa: BLE001
        return False

    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="info"))
    thread = threading.Thread(target=server.run, name="archive-server", daemon=True)
    with _lock:
        _server = server
        _tray_icon = tray_icon
        _keep_running = tray_icon is not None
        _shutting_down = False
    thread.start()
    if not _wait_until_up(host, port):
        server.should_exit = True
        thread.join(timeout=5)
        reset_runtime_state()
        return False
    try:
        created = webview.create_window(TITLE, url, width=1280, height=840, min_size=(900, 600))
        with _lock:
            _window = created
        created.events.closing += _on_closing
        webview.start()
    except Exception:  # noqa: BLE001
        with _lock:
            _window = None
        server.should_exit = True
        thread.join(timeout=10)
        reset_runtime_state()
        return False
    request_shutdown(destroy_window=False)
    thread.join(timeout=60)
    reset_runtime_state()
    return True


def attach_tray(icon) -> None:
    global _tray_icon, _keep_running
    with _lock:
        _tray_icon = icon
        _keep_running = icon is not None


def shutdown_from_tray() -> None:
    request_shutdown(destroy_window=True)
