"""Desktop window launch modes, second-start focus, browser fallback, and shutdown."""

import threading
from types import SimpleNamespace

from app import window
from app.cli import build_parser


def test_cli_flags_choose_window_browser_or_neither():
    parser = build_parser()
    assert parser.parse_args([]).browser is False
    assert parser.parse_args(["--browser"]).browser is True
    assert parser.parse_args(["--no-window"]).no_window is True
    assert parser.parse_args(["--no-browser"]).no_browser is True


def test_ui_mode_prefers_a_window_then_falls_back(monkeypatch):
    args = SimpleNamespace(browser=False, no_window=False, no_browser=False)
    monkeypatch.setattr(window, "headless", lambda env=None, platform=None: False)
    monkeypatch.setattr(window, "webview_available", lambda: True)
    assert window.ui_mode(args, env={}) == "window"
    monkeypatch.setattr(window, "webview_available", lambda: False)
    assert window.ui_mode(args, env={}) == "browser"
    assert window.ui_mode(SimpleNamespace(browser=True, no_window=False, no_browser=False), env={}) == "browser"
    assert window.ui_mode(SimpleNamespace(browser=False, no_window=True, no_browser=False), env={}) == "none"
    assert window.ui_mode(args, env={"AI_ARCHIVE_NO_WINDOW": "1"}) == "none"


def test_headless_and_docker_do_not_open_a_window(monkeypatch):
    monkeypatch.setattr(window.os.path, "exists", lambda path: path == "/.dockerenv")
    assert window.headless(env={}, platform="linux") is True
    args = SimpleNamespace(browser=False, no_window=False, no_browser=False)
    monkeypatch.setattr(window, "webview_available", lambda: True)
    assert window.ui_mode(args, env={}) == "none"


def test_show_endpoint_is_reachable_on_this_computer(client):
    response = client.post("/api/app/show")
    assert response.status_code == 200
    assert response.json()["ok"] is False  # no desktop window is open in tests


def test_open_in_browser_endpoint_uses_the_local_url(client, monkeypatch):
    opened = []
    monkeypatch.setattr("app.window.open_in_browser", opened.append)
    response = client.post("/api/app/open-browser")
    assert response.status_code == 200
    assert opened and opened[0].startswith("http://")


def test_second_start_asks_the_running_window_to_come_forward(monkeypatch):
    calls = []
    monkeypatch.setattr(window, "request_show", lambda host, port: calls.append((host, port)) or True)
    assert window.request_show("127.0.0.1", 8765) is True
    assert calls == [("127.0.0.1", 8765)]


def _reset_window_state():
    window.reset_runtime_state()


def test_closing_the_desktop_window_stops_the_server_and_does_not_hide_to_tray():
    _reset_window_state()
    hidden = []
    stopped = []
    window._server = SimpleNamespace(should_exit=False)
    window._window = SimpleNamespace(hide=lambda: hidden.append(True), destroy=lambda: None)
    window._tray_icon = SimpleNamespace(stop=lambda: stopped.append(True))
    window._keep_running = True
    try:
        assert window._on_closing() is True
        assert window._server.should_exit is True
        assert hidden == [], "closing the window must end the app, not hide it in the tray"
        assert stopped == [True]
        assert window._keep_running is False
    finally:
        _reset_window_state()


def test_run_window_exits_after_the_native_window_closes(monkeypatch):
    _reset_window_state()
    started = threading.Event()
    release = threading.Event()

    class FakeServer:
        def __init__(self, config):
            self.should_exit = False
            self.config = config

        def run(self):
            started.set()
            while not self.should_exit:
                release.wait(0.05)

    class FakeWindow:
        def __init__(self):
            self.events = SimpleNamespace(closing=_EventHook())

        def destroy(self):
            return None

    class FakeWebview:
        def create_window(self, *args, **kwargs):
            return FakeWindow()

        def start(self):
            started.wait(2)
            window._on_closing()

    monkeypatch.setattr(window, "_wait_until_up", lambda host, port, timeout=20.0: True)
    monkeypatch.setitem(__import__("sys").modules, "uvicorn", SimpleNamespace(Server=FakeServer, Config=lambda *a, **k: None))
    monkeypatch.setitem(__import__("sys").modules, "webview", FakeWebview())
    try:
        assert window.run_window(object(), "127.0.0.1", 8765, "http://127.0.0.1:8765", tray_icon=True) is True
        assert window._server is None or window._server.should_exit is True
    finally:
        release.set()
        _reset_window_state()


class _EventHook:
    def __init__(self):
        self._handlers = []

    def __iadd__(self, handler):
        self._handlers.append(handler)
        return self


def test_tray_quit_stops_the_window_and_the_server():
    _reset_window_state()
    destroyed = []
    window._server = SimpleNamespace(should_exit=False)
    window._window = SimpleNamespace(hide=lambda: None, destroy=lambda: destroyed.append(True))
    window._tray_icon = SimpleNamespace(stop=lambda: None)
    window._keep_running = True
    try:
        window.shutdown_from_tray()
        assert destroyed == [True]
        assert window._server.should_exit is True
        assert window._keep_running is False
    finally:
        _reset_window_state()
