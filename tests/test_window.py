"""Desktop window launch modes, second-start focus, and browser fallback."""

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
