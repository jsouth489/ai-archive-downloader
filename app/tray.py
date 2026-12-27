"""Optional tray icon for the Windows build: Open, Pause queue, Quit.

The icon needs the pystray and Pillow packages, which the app does not require. Without them,
or with no display, the app runs exactly as `offline-ai-archive` does.
"""

from __future__ import annotations

import os
import sys
import threading
import webbrowser


def headless(env: dict | None = None, platform: str | None = None) -> bool:
    env = os.environ if env is None else env
    platform = platform or sys.platform
    if platform.startswith("win") or platform == "darwin":
        return False
    return not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))


def load_pystray():
    """Return (pystray, Image, ImageDraw), or None when the packages are missing."""
    try:
        import pystray  # type: ignore[import-not-found]
        from PIL import Image, ImageDraw  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001 - any import problem means no icon
        return None
    return pystray, Image, ImageDraw


class TrayApp:
    """Runs uvicorn in a thread so the icon can stop it through the normal shutdown path."""

    def __init__(self, app, host: str, port: int, server_factory=None):
        self.app = app
        self.url = f"http://{'127.0.0.1' if host in {'0.0.0.0', '::'} else host}:{port}"  # noqa: S104  # nosec B104
        if server_factory is None:
            import uvicorn

            def server_factory(app):
                return uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="info"))

        self.server = server_factory(app)
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.thread = threading.Thread(target=self.server.run, name="archive-server", daemon=True)
        self.thread.start()

    def open(self, *_args) -> None:
        webbrowser.open(self.url)

    def pause(self, *_args) -> None:
        self.app.state.queue.pause_all()

    def quit(self, icon=None, *_args) -> None:
        self.server.should_exit = True  # uvicorn runs the app's shutdown, which saves queue state
        if self.thread is not None:
            self.thread.join(timeout=60)
        if icon is not None:
            icon.stop()

    def menu_items(self) -> list[tuple[str, object]]:
        return [("Open", self.open), ("Pause queue", self.pause), ("Quit", self.quit)]


def _icon_image(image_module, draw_module):
    image = image_module.new("RGB", (64, 64), (32, 64, 128))
    draw = draw_module.Draw(image)
    draw.rectangle((14, 18, 50, 46), outline=(255, 255, 255), width=4)
    return image


def run_tray(args) -> int:
    from app.cli import run_server

    if getattr(args, "check", False):
        ready = load_pystray() is not None
        print("The tray icon packages are here." if ready else "The tray icon needs the pystray and Pillow packages.")
        return 0 if ready else 1
    libs = None if headless() else load_pystray()
    if libs is None:
        return run_server(args)
    pystray, image_module, draw_module = libs
    from app.cli import _data_dir, already_running, check_host
    from app.config import AppConfig
    from app.main import create_app

    host = check_host(args.host, args.allow_network)
    if already_running(host, args.port, not args.no_browser):
        return 0
    os.environ["AI_ARCHIVE_DATA_DIR"] = str(_data_dir(args.data_dir))
    os.environ["AI_ARCHIVE_HOST"] = host
    os.environ["AI_ARCHIVE_PORT"] = str(args.port)
    os.environ["AI_ARCHIVE_OPEN_BROWSER"] = "0" if args.no_browser else "1"
    os.environ["AI_ARCHIVE_NO_DEFAULT_APP"] = "1"
    tray = TrayApp(create_app(AppConfig.from_env()), host, args.port)
    tray.start()
    menu = pystray.Menu(*(pystray.MenuItem(label, action, default=label == "Open") for label, action in tray.menu_items()))
    pystray.Icon("offline-ai-archive", _icon_image(image_module, draw_module), "Offline AI Archive", menu).run()
    return 0
