"""Closing the desktop window or quitting from the browser stops the process cleanly."""

from types import SimpleNamespace

from app import window


class FakeServer:
    def __init__(self):
        self.should_exit = False


class FakeThread:
    def __init__(self):
        self.joined = None
        self._alive = True

    def is_alive(self):
        return self._alive and not getattr(self, "stopped", False)

    def join(self, timeout=None):
        self.joined = timeout
        self._alive = False


def test_window_close_stops_the_server_instead_of_hiding_to_the_tray(monkeypatch):
    server = FakeServer()
    thread = FakeThread()
    exits = []
    monkeypatch.setattr(window, "_server", server)
    monkeypatch.setattr(window, "_server_thread", thread)
    monkeypatch.setattr(window, "_tray_icon", SimpleNamespace(stop=lambda: exits.append("tray")))
    monkeypatch.setattr(window, "_keep_running", True)
    monkeypatch.setattr(window, "_shutting_down", False)
    monkeypatch.setattr(window, "_force_exit", False)
    monkeypatch.setattr(window, "_window", None)

    assert window._on_closing() is True
    assert server.should_exit is True
    assert window._keep_running is False
    assert "tray" in exits

    window._on_closed()
    assert thread.joined == window.SHUTDOWN_SECONDS


def test_shutdown_force_exit_runs_when_enabled(monkeypatch):
    called = []
    monkeypatch.setattr(window, "_server", FakeServer())
    monkeypatch.setattr(window, "_server_thread", FakeThread())
    monkeypatch.setattr(window, "_tray_icon", None)
    monkeypatch.setattr(window, "_shutting_down", False)
    monkeypatch.setattr(window, "_force_exit", True)
    monkeypatch.setattr(window, "_window", None)
    monkeypatch.setattr(window.os, "_exit", lambda code: called.append(code))
    window.shutdown_runtime(timeout=0.1, force=True)
    assert called == [0]


def test_quit_endpoint_asks_the_server_to_stop(client, monkeypatch):
    stopped = []
    monkeypatch.setattr("app.window.shutdown_runtime", lambda **kwargs: stopped.append(kwargs))
    response = client.post("/api/app/quit")
    assert response.status_code == 200
    assert response.json()["ok"] is True
