"""P2-10: the app update check and the optional tray icon."""

import time
from pathlib import Path

from fastapi.testclient import TestClient

from app import __version__
from app.main import create_app
from app.self_update import STATE_NAME, SelfUpdate, parse_version
from app.tray import TrayApp, headless, load_pystray
from tests.conftest import AUTH, make_config


def _releases(*tags, prerelease=()):
    return [
        {"tag_name": tag, "draft": False, "prerelease": tag in prerelease, "html_url": f"https://github.com/owner/app/releases/tag/{tag}"}
        for tag in tags
    ]


def _files(folder: Path) -> list[str]:
    return sorted(str(path.relative_to(folder)) for path in folder.rglob("*"))


def test_newer_release_is_reported_and_saved(tmp_path):
    seen = []

    def fetch(url):
        seen.append(url)
        return _releases("v99.0.0", "v100.0.0-rc1", "v6.0.0", prerelease=("v100.0.0-rc1",))

    result = SelfUpdate(tmp_path, lambda: "owner/app", fetch=fetch, clock=lambda: 123.0).check()
    assert seen == ["https://api.github.com/repos/owner/app/releases?per_page=20"]
    assert result["latest"] == "v99.0.0" and result["newer"] is True and result["current"] == __version__
    assert result["page_url"] == "https://github.com/owner/app/releases/tag/v99.0.0"
    assert (tmp_path / STATE_NAME).exists()
    assert SelfUpdate(tmp_path, lambda: "owner/app").status()["latest"] == "v99.0.0"


def test_same_version_and_bad_inputs(tmp_path):
    same = SelfUpdate(tmp_path, lambda: "owner/app", fetch=lambda url: _releases("v" + __version__)).check()
    assert same["newer"] is False and "newest" in same["message"]
    unset = SelfUpdate(tmp_path, lambda: "", fetch=lambda url: (_ for _ in ()).throw(AssertionError("no fetch"))).check()
    assert unset["newer"] is False and "Set the app's GitHub repo" in unset["message"]

    def offline(url):
        raise OSError("no route")

    down = SelfUpdate(tmp_path, lambda: "owner/app", fetch=offline).check()
    assert "Could not reach GitHub" in down["message"]
    foreign = SelfUpdate(tmp_path, lambda: "owner/app", fetch=lambda url: [{"tag_name": "v99.0.0", "html_url": "https://evil.example/x"}]).check()
    assert foreign["page_url"] == "https://github.com/owner/app/releases"
    assert parse_version("v6.0.0") == (6, 0, 0) and parse_version("latest") is None


def test_route_never_writes_under_the_archive(tmp_path):
    config = make_config(tmp_path)
    config.latest_fetch = lambda url: _releases("v99.0.0")
    app = create_app(config)
    archive = tmp_path / "nas"
    with TestClient(app) as client:
        before = _files(archive)
        assert client.post("/api/settings", json={"app_update_repo": "not a repo"}, headers=AUTH).status_code == 400
        assert client.post("/api/settings", json={"app_update_repo": "owner/app"}, headers=AUTH).status_code == 200
        assert client.get("/api/app/update", headers=AUTH).json()["current"] == __version__
        checked = client.post("/api/app/update/check", headers=AUTH).json()
        assert checked["newer"] is True and checked["latest"] == "v99.0.0"
        assert _files(archive) == before
    assert (tmp_path / "data" / STATE_NAME).exists()


def test_tray_is_headless_safe_and_quits_through_shutdown():
    assert headless({}, "linux") is True
    assert headless({"DISPLAY": ":0"}, "linux") is False
    assert headless({}, "win32") is False
    load_pystray()  # returns None or the modules, and never needs a display to import

    class Server:
        should_exit = False
        ran = False

        def run(self):
            self.ran = True
            while not self.should_exit:
                time.sleep(0.01)

    class Queue:
        paused = False

        def pause_all(self):
            self.paused = True

    class App:
        class state:
            queue = Queue()

    tray = TrayApp(App(), "127.0.0.1", 8765, server_factory=lambda app: Server())
    assert [label for label, _ in tray.menu_items()] == ["Open", "Pause queue", "Quit"]
    tray.start()
    tray.pause()
    assert App.state.queue.paused is True
    tray.quit()
    assert tray.server.should_exit is True and not tray.thread.is_alive()
    assert tray.url == "http://127.0.0.1:8765"
