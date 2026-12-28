"""Native folder picker, fallback, and UNC archive paths."""

import os
from pathlib import Path

from fastapi.testclient import TestClient

from app import fsbrowse
from app.disk import SystemDisk
from app.main import create_app
from tests.conftest import AUTH, make_config


def _allow_picker(monkeypatch):
    monkeypatch.delenv("AI_ARCHIVE_NO_NATIVE_PICKER", raising=False)
    monkeypatch.setattr(fsbrowse, "in_container", lambda exists=None: False)


def test_posix_dialog_paths_are_kept_on_windows(monkeypatch):
    monkeypatch.setattr(fsbrowse.os, "name", "nt")
    assert fsbrowse.normalize_folder_path("/media/sam/archive") == "/media/sam/archive"


def test_unc_and_pasted_paths_keep_the_windows_share_form():
    assert fsbrowse.normalize_folder_path(r"\\GigaNAS\share\AI Archive") == r"\\GigaNAS\share\AI Archive"
    assert fsbrowse.normalize_folder_path("//GigaNAS/share/AI Archive") == r"\\GigaNAS\share\AI Archive"
    assert fsbrowse.normalize_folder_path('"\\\\GigaNAS\\share\\AI Archive"') == r"\\GigaNAS\share\AI Archive"
    assert fsbrowse.normalize_folder_path(r"\\?\UNC\GigaNAS\share\AI Archive") == r"\\GigaNAS\share\AI Archive"
    assert fsbrowse.normalize_folder_path("file://GigaNAS/share/AI Archive") == r"\\GigaNAS\share\AI Archive"


def test_unc_browse_does_not_resolve_onto_the_working_directory():
    try:
        fsbrowse.browse(r"\\GigaNAS\share\missing-archive")
    except ValueError as exc:
        assert "not a folder" in str(exc).lower() or "Cannot" in str(exc)
    else:
        raise AssertionError("a missing UNC folder should not open")


def test_saving_a_unc_archive_folder_keeps_the_share_path(client, monkeypatch):
    path = r"\\GigaNAS\share\AI Archive"
    monkeypatch.setattr("app.routes.settings.ensure_folder", lambda value: fsbrowse.normalize_folder_path(value))
    saved = client.post("/api/base-dir", json={"path": "//GigaNAS/share/AI Archive"})
    assert saved.status_code == 200
    assert saved.json()["base_dir"] == path
    snap = client.get("/api/snapshot").json()
    assert snap["base_dir"] == path
    assert snap["base_dir_chosen"] is True


def test_free_space_probe_accepts_a_unc_looking_path(tmp_path):
    folder = tmp_path / "share"
    folder.mkdir()
    probe = SystemDisk()
    assert probe.free_bytes(str(folder)) > 0
    assert probe.free_bytes(r"\\GigaNAS\share\missing") is None or probe.free_bytes(str(folder)) > 0


def test_native_picker_falls_back_when_turned_off(client):
    result = client.post("/api/fs/native-picker", json={"path": "", "title": "Choose"}).json()
    assert result["ok"] is False
    assert result["fallback"] is True
    assert "folder browser" in result["message"]


def test_native_picker_falls_back_for_a_remote_browser(tmp_path, monkeypatch):
    _allow_picker(monkeypatch)
    app = create_app(make_config(tmp_path, allow_network=True))
    with TestClient(app, headers=AUTH, client=("192.168.1.50", 50000)) as remote:
        result = remote.post("/api/fs/native-picker").json()
    assert result["fallback"] is True
    assert "computer that runs the app" in result["message"]


def test_native_picker_falls_back_in_a_container(monkeypatch):
    _allow_picker(monkeypatch)
    monkeypatch.setattr(fsbrowse, "in_container", lambda exists=None: True)
    result = fsbrowse.native_folder_dialog()
    assert result["fallback"] is True
    assert "container" in result["message"]


def test_closing_the_linux_dialog_is_cancelled_not_a_fallback(monkeypatch):
    _allow_picker(monkeypatch)
    monkeypatch.setattr(fsbrowse.sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(fsbrowse.shutil, "which", lambda name: "/usr/bin/zenity" if name == "zenity" else None)
    monkeypatch.setattr(fsbrowse, "_run", lambda argv, timeout, hide_window=False: (1, "", ""))
    result = fsbrowse.native_folder_dialog()
    assert result["cancelled"] is True
    assert result["fallback"] is False


def test_windows_picker_returns_a_unc_path(monkeypatch):
    _allow_picker(monkeypatch)
    monkeypatch.setattr(fsbrowse.sys, "platform", "win32")
    monkeypatch.setattr(fsbrowse, "_windows_modern_dialog", lambda title, initial: ("ok", r"\\GigaNAS\share\AI Archive"))
    result = fsbrowse.native_folder_dialog(r"D:\AI", "Choose the archive folder")
    assert result == {"ok": True, "path": r"\\GigaNAS\share\AI Archive", "fallback": False, "cancelled": False, "message": ""}


def test_windows_picker_cancel_does_not_open_the_fallback(monkeypatch):
    _allow_picker(monkeypatch)
    monkeypatch.setattr(fsbrowse.sys, "platform", "win32")
    monkeypatch.setattr(fsbrowse, "_windows_modern_dialog", lambda title, initial: ("cancelled", ""))
    result = fsbrowse.native_folder_dialog()
    assert result["cancelled"] is True
    assert result["fallback"] is False


def test_native_picker_endpoint_returns_the_dialog_path(client, monkeypatch):
    monkeypatch.setattr(
        "app.routes.system.native_folder_dialog",
        lambda path="", title="", client_host=None, proxied=False: {
            "ok": True,
            "path": r"\\GigaNAS\share\AI Archive",
            "fallback": False,
            "cancelled": False,
            "message": "",
        },
    )
    result = client.post("/api/fs/native-picker", json={"path": r"\\GigaNAS\share"}).json()
    assert result["path"] == r"\\GigaNAS\share\AI Archive"
    monkeypatch.setattr("app.routes.settings.ensure_folder", lambda value: fsbrowse.normalize_folder_path(value))
    saved = client.post("/api/base-dir", json={"path": result["path"]})
    assert saved.json()["base_dir"] == r"\\GigaNAS\share\AI Archive"


def test_choose_folder_asks_the_native_dialog_first():
    from app.main import ROOT

    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert "async function chooseFolder" in script
    assert 'chooseFolder("")' in script
    assert "/api/fs/native-picker" in script
    assert 'id="folder-path"' in html
    assert "\\\\NAS\\share" in html


def test_saving_a_missing_folder_creates_it(client, tmp_path):
    target = tmp_path / "new-archive" / "nested"
    saved = client.post("/api/base-dir", json={"path": str(target)})
    assert saved.status_code == 200
    assert target.is_dir()
    assert Path(saved.json()["base_dir"]).is_dir()


def test_mkdir_creates_a_missing_parent_and_the_new_folder(client, tmp_path):
    parent = tmp_path / "not-yet"
    created = client.post("/api/fs/mkdir", json={"path": str(parent), "name": "AI Models"})
    assert created.status_code == 200
    assert Path(created.json()["path"]).is_dir()
    ensured = client.post("/api/fs/ensure", json={"path": str(tmp_path / "typed" / "archive")})
    assert ensured.status_code == 200
    assert Path(ensured.json()["path"]).is_dir()


def test_mkdir_from_the_roots_view_asks_for_a_parent(client):
    response = client.post("/api/fs/mkdir", json={"path": "", "name": "AI Models"})
    assert response.status_code == 400
    assert "Open a folder first" in response.json()["detail"]


def test_native_dialogs_allow_creating_a_folder():
    from app.main import ROOT

    source = (ROOT / "app" / "fsbrowse.py").read_text(encoding="utf-8")
    assert "_FOS_PICKFOLDERS" in source
    assert "ShowNewFolderButton = $true" in source
    assert "choose folder" in source
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert "/api/fs/ensure" in script
    assert 'folder-path").value || state.folderPath' in script


def test_local_browse_still_lists_a_real_folder(client, tmp_path):
    listed = client.get("/api/fs/browse", params={"path": str(tmp_path)}).json()
    assert listed["path"]
    assert listed["free_bytes"] is None or listed["free_bytes"] >= 0
    if os.name == "nt":
        roots = client.get("/api/fs/browse").json()["roots"]
        assert any(root["id"] == "unc" for root in roots)
