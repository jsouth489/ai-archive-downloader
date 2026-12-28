"""Windows installer script, shortcuts, and process shutdown during setup."""

import re

from app.config import ROOT

ISS = ROOT / "packaging" / "windows" / "installer.iss"
SPEC = ROOT / "packaging" / "windows" / "offline-ai-archive.spec"
ICON = ROOT / "packaging" / "windows" / "app.ico"


def _iss() -> str:
    return ISS.read_text(encoding="utf-8")


def test_desktop_shortcut_is_created_by_default():
    text = _iss()
    assert 'Name: "desktopicon"' in text
    task = next(line for line in text.splitlines() if 'Name: "desktopicon"' in line)
    assert "unchecked" not in task.lower()
    assert r'Name: "{autodesktop}\Offline AI Archive"' in text or r'Name: "{userdesktop}\Offline AI Archive"' in text
    desktop = next(line for line in text.splitlines() if "Offline AI Archive" in line and "desktop" in line.lower() and line.strip().startswith("Name:"))
    assert "Tasks: desktopicon" in desktop
    assert r"{app}\OfflineAIArchive.exe" in desktop


def test_start_menu_shortcut_uninstall_entry_and_launch_on_finish():
    text = _iss()
    assert r'Name: "{group}\Offline AI Archive"' in text
    assert r'Filename: "{app}\OfflineAIArchive.exe"' in text
    assert "UninstallDisplayName=Offline AI Archive" in text
    assert r"DefaultDirName={localappdata}\Programs\Offline AI Archive" in text
    assert r'Filename: "{app}\OfflineAIArchive.exe"' in text
    run = text[text.index("[Run]") :]
    assert "postinstall" in run
    assert "Start Offline AI Archive now" in run
    assert "Flags: unchecked" not in text


def test_installer_force_closes_running_copies_before_replacing_files():
    text = _iss()
    assert "CloseApplications=force" in text
    assert "RestartApplications=no" in text
    assert "PrepareToInstall" in text
    assert "InitializeUninstall" in text
    assert "taskkill.exe" in text
    assert "OfflineAIArchive.exe" in text
    assert "offline-ai-archive.exe" in text
    assert "/F /T /IM" in text
    # Restart Manager alone cannot close a tray or hidden window, so setup must kill the process tree.
    assert re.search(r"function PrepareToInstall\(var NeedsRestart: Boolean\): String;", text)
    code = text[text.index("[Code]") :]
    for line in code.splitlines():
        stripped = line.strip()
        assert not stripped.startswith(";"), "Pascal [Code] comments must use //, not ;"


def test_windows_build_embeds_the_app_icon():
    spec = SPEC.read_text(encoding="utf-8")
    assert ICON.is_file() and ICON.stat().st_size > 1000
    assert ICON.read_bytes()[:4] == b"\x00\x00\x01\x00"
    assert "app.ico" in spec
    assert "icon=None" not in spec
    iss = _iss()
    assert "SetupIconFile=app.ico" in iss
    assert r"UninstallDisplayIcon={app}\OfflineAIArchive.exe" in iss


def test_release_workflow_builds_the_installer_from_the_windows_script():
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert r"packaging\windows\installer.iss" in release
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "windows-installer" in ci
    assert "OfflineAIArchive-Setup" in ci or "installer.iss" in ci
