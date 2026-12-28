"""Starting from an icon: no console window, one copy at a time, and problems shown on screen."""

import contextlib
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import __version__, cli, desktop
from app.main import create_app
from tests.conftest import make_config

PAGE = "<html><title>Offline AI Archive</title></html>"


@contextlib.contextmanager
def answering(pages: dict[str, str]):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = pages.get(self.path)
            self.send_response(200 if body is not None else 404)
            self.end_headers()
            self.wfile.write((body or "").encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


def health(version: str) -> str:
    return f'{{"ok": true, "app": "offline-ai-archive", "version": "{version}"}}'


@pytest.fixture
def opened(monkeypatch):
    urls = []
    monkeypatch.setattr("webbrowser.open", urls.append)
    return urls


@pytest.fixture
def alerts(monkeypatch):
    shown = []
    monkeypatch.setattr(desktop, "alert", lambda text: shown.append(text) or True)
    return shown


def test_health_names_the_app_and_tells_only_this_computer_its_version(tmp_path):
    app = create_app(make_config(tmp_path))
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        assert client.get("/api/health").json() == {"ok": True, "app": "offline-ai-archive", "version": __version__}


def test_port_owner_tells_the_app_from_an_old_copy_and_from_anything_else():
    with answering({"/api/health": health("9.0.2")}) as port:
        assert desktop.port_owner("127.0.0.1", port) == ("app", "9.0.2")
        assert desktop.port_owner("0.0.0.0", port) == ("app", "9.0.2")  # noqa: S104
    assert desktop.port_owner("127.0.0.1", port) == ("free", "")
    with answering({"/api/health": '{"ok":true}', "/": PAGE}) as port:  # 9.0.1 and older
        assert desktop.port_owner("127.0.0.1", port) == ("app", "")
    with answering({"/api/health": '{"ok":true}', "/": "<title>Some other server</title>"}) as port:
        assert desktop.port_owner("127.0.0.1", port) == ("other", "")
    with answering({}) as port:
        assert desktop.port_owner("127.0.0.1", port) == ("other", "")


@pytest.mark.parametrize("command", [[], ["tray"]])
def test_a_second_start_of_the_same_version_opens_the_running_one(command, opened, alerts, monkeypatch, capsys):
    monkeypatch.setattr("app.tray.headless", lambda: False)
    monkeypatch.setattr("app.tray.load_pystray", lambda: (None, None, None))
    with answering({"/api/health": health(__version__)}) as port:
        monkeypatch.setattr("app.window.request_show", lambda host, port: False)
        assert cli.main(["--port", str(port), "--browser", *command]) == 0
        assert opened == [f"http://127.0.0.1:{port}"]
        assert cli.main(["--port", str(port), "--no-browser", *command]) == 0
    assert len(opened) == 1 and alerts == []
    assert "already running" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("pages", "words"),
    [
        ({"/api/health": health("9.0.0")}, ("Another version", "9.0.0", "Quit the running one")),
        ({"/api/health": '{"ok": true}', "/": PAGE}, ("Another version", "9.0.1 or older")),
        ({}, ("Something else", "--port")),
    ],
)
def test_a_clash_is_said_and_never_opened_in_the_browser(pages, words, opened, alerts, monkeypatch, capsys):
    monkeypatch.setattr("app.tray.headless", lambda: False)
    monkeypatch.setattr("app.tray.load_pystray", lambda: (None, None, None))
    with answering(pages) as port:
        assert cli.main(["--port", str(port), "tray"]) == 2
        printed = capsys.readouterr().err
        assert all(word in printed for word in words), printed
        assert alerts == [printed.strip()], "an icon start has no terminal, so it also goes on screen"
        assert cli.main(["--port", str(port)]) == 2
    assert opened == [] and len(alerts) == 1


@pytest.fixture
def no_console(monkeypatch, tmp_path):
    """What a windowed Windows program sees, once the test calls drop_console. Put everything back afterwards."""
    monkeypatch.setattr(desktop, "_windowless", False)
    monkeypatch.setattr(subprocess.Popen, "__init__", subprocess.Popen.__init__)
    monkeypatch.setenv("AI_ARCHIVE_DATA_DIR", str(tmp_path / "data"))
    return tmp_path / "data" / desktop.LOG_NAME


def drop_console(monkeypatch) -> None:
    # In the test itself, because pytest puts its own streams back after the fixtures run.
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)


def test_without_a_console_the_output_goes_to_the_log(no_console, monkeypatch):
    drop_console(monkeypatch)
    seen = []

    def main(argv):
        seen.append(argv)
        print("hello from the app")
        print("a warning", file=sys.stderr)
        return 0

    monkeypatch.setattr(cli, "main", main)
    assert desktop.run([]) == 0
    assert seen == [[]], "a double-click starts the desktop window"
    text = no_console.read_text(encoding="utf-8")
    assert "hello from the app" in text and "a warning" in text


def test_the_log_follows_the_data_dir_option_and_does_not_grow_forever(no_console, monkeypatch, tmp_path):
    drop_console(monkeypatch)
    monkeypatch.setattr(cli, "main", lambda argv: print("second") or 0)
    folder = tmp_path / "other"
    folder.mkdir()
    (folder / desktop.LOG_NAME).write_text("first", encoding="utf-8")
    monkeypatch.setattr(desktop, "LOG_MAX_BYTES", 3)
    assert desktop.run(["--data-dir", str(folder), "sync"]) == 0
    assert (folder / desktop.LOG_NAME).read_text(encoding="utf-8").strip() == "second"
    assert (folder / (desktop.LOG_NAME + ".1")).read_text(encoding="utf-8") == "first"


def test_a_crash_without_a_console_is_logged_and_shown_but_a_scheduled_command_never_waits(no_console, monkeypatch, alerts):
    drop_console(monkeypatch)
    def broken(argv):
        raise RuntimeError("no disk")

    monkeypatch.setattr(cli, "main", broken)
    assert desktop.run([]) == 1
    assert "no disk" in no_console.read_text(encoding="utf-8")
    assert len(alerts) == 1 and str(no_console) in alerts[0]
    drop_console(monkeypatch)
    assert desktop.run(["sync"]) == 1
    assert len(alerts) == 1


def test_tools_started_without_a_console_get_no_window_of_their_own(no_console, monkeypatch):
    flags = []

    def record(self, *args, creationflags=0, **kwargs):
        flags.append(creationflags)
        self.returncode = 0  # nothing really started

    monkeypatch.setattr(subprocess.Popen, "__init__", record)
    desktop.hide_child_windows()
    subprocess.Popen(["git", "--version"])
    subprocess.Popen(["git"], creationflags=0x10)
    assert flags == [desktop.CREATE_NO_WINDOW, 0x10]


def test_with_a_console_nothing_changes(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "main", lambda argv: seen.append(argv) or 0)
    before = (sys.stdout, sys.stderr, subprocess.Popen.__init__)
    assert desktop.run([]) == 0
    assert seen == [[]], "offline-ai-archive.exe with no words starts the app, as the command does"
    assert (sys.stdout, sys.stderr, subprocess.Popen.__init__) == before


def test_the_mac_alert_passes_its_text_as_data(monkeypatch):
    calls = []
    monkeypatch.setattr(desktop.sys, "platform", "darwin")
    monkeypatch.setattr(desktop.sys, "stderr", SimpleNamespace(isatty=lambda: False, write=lambda text: None))
    monkeypatch.setattr(desktop.subprocess, "run", lambda argv, **kwargs: calls.append(argv))
    text = 'a "quoted" problem'
    assert desktop.alert(text) is True
    assert calls[0][0] == "/usr/bin/osascript" and calls[0][-1] == text
    assert not any(text in part for part in calls[0][:-1])


def test_windows_instance_mutex_is_held_for_the_life_of_the_process(monkeypatch):
    created = []

    class Kernel:
        def CreateMutexW(self, security, owner, name):
            created.append((owner, name))
            return 42

    monkeypatch.setattr(desktop.sys, "platform", "linux")
    monkeypatch.setattr(desktop, "_mutex_handle", None)
    assert desktop.hold_instance_mutex() is False
    monkeypatch.setattr(desktop.sys, "platform", "win32")
    monkeypatch.setattr(desktop, "_create_mutex", lambda name: created.append((True, name)) or 42)
    assert desktop.hold_instance_mutex() is True
    assert created == [(True, desktop.INSTANCE_MUTEX)]
    assert desktop.hold_instance_mutex() is True
    assert created == [(True, desktop.INSTANCE_MUTEX)], "the mutex is created once per process"


def test_tray_check_says_whether_the_icon_can_show(monkeypatch, capsys):
    monkeypatch.setattr("app.tray.load_pystray", lambda: None)
    assert cli.main(["tray", "--check"]) == 1
    monkeypatch.setattr("app.tray.load_pystray", lambda: (1, 2, 3))
    assert cli.main(["tray", "--check"]) == 0
    assert "packages are here" in capsys.readouterr().out
