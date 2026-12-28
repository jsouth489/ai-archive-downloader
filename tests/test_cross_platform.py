"""macOS and Linux behave as well as Windows: commands, hints, folders, scheduling and start.sh."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app import fsbrowse, prereqs
from app.commands import default_shell, display_command, posix_text, setup_text
from app.sync import CRON_EXAMPLE, SCHEDULE_HELP, SCHTASKS_EXAMPLE

ROOT = Path(__file__).resolve().parents[1]
HF = {
    "method": "hf_files",
    "src": "ggml-org/Qwen4-35B-A3B-GGUF",
    "relpath": "01-llms/Qwen4-35B-A3B",
    "include": ["*Q4_K_M*"],
    "exclude": [],
    "source_command": None,
}


def test_the_shell_follows_the_computer():
    assert default_shell(nt=True) == "powershell"
    assert default_shell(nt=False) == "sh"


def test_sh_commands_use_forward_slashes_and_a_quoted_folder():
    text = display_command(HF, "/Volumes/share/AI Archive", "sh")
    first, rest = text.split("\n", 1)
    assert first == "AI='/Volumes/share/AI Archive'"
    assert '--local-dir "$AI/01-llms/Qwen4-35B-A3B"' in rest
    assert "--include '*Q4_K_M*'" in rest
    assert "\\" not in text
    assert display_command(HF, "/home/o'neil/ai", "sh").startswith("AI='/home/o'\\''neil/ai'")


def test_the_powershell_form_is_unchanged():
    text = display_command(HF, r"\\nas\share\AI Archive", "powershell")
    assert text.startswith('$AI = "\\\\nas\\share\\AI Archive"')
    assert r'"$AI\01-llms\Qwen4-35B-A3B"' in text


def test_catalog_commands_turn_into_sh():
    item = {
        "source_command": 'curl.exe -L --create-dirs -o "$AI\\02-coding-security\\opencode\\opencode-linux-x64.tar.gz" https://example.com/a.tar.gz'
    }
    text = display_command(item, "/srv/ai", "sh")
    assert 'curl -L --create-dirs -o "$AI/02-coding-security/opencode/opencode-linux-x64.tar.gz" https://example.com/a.tar.gz' in text
    assert "curl.exe" not in text and "only runs on Windows" not in text
    http = {"method": "http", "relpath": "07-image/x.zip", "download_url": "https://example.com/x.zip"}
    assert 'curl -L -C - --create-dirs -o "$AI/07-image/x.zip"' in display_command(http, "/srv/ai", "sh")
    assert posix_text('pip download torch -d "$AI\\04-python\\wheels"') == 'pip download torch -d "$AI/04-python/wheels"'


def test_windows_only_tools_say_so_in_sh():
    item = {"source_command": 'vs_BuildTools.exe --layout "$AI\\08-build\\vs" --lang en-US'}
    text = display_command(item, "/srv/ai", "sh")
    assert text.startswith("# This tool only runs on Windows.")
    assert "powershell" != default_shell(nt=False)


def test_every_catalog_command_has_no_backslash_paths_in_sh():
    import json

    catalog = json.loads((ROOT / "data" / "catalog.json").read_text(encoding="utf-8"))
    for item in catalog["items"]:
        text = display_command(item, "/srv/ai", "sh")
        assert "$AI\\" not in text, item["id"]
        assert "curl.exe" not in text, item["id"]
    setup = setup_text(catalog["setup_powershell"], "/srv/ai", "sh")
    assert setup.startswith("AI='/srv/ai'\npython3 -m pip install")
    assert setup_text(catalog["setup_powershell"], r"D:\AI", "powershell").startswith('$AI = "D:\\AI"')


def test_install_hints_match_the_system():
    assert "winget" in prereqs.fix_for("git", prereqs.GIT_FIX, "win32")
    assert "brew" in prereqs.fix_for("git", prereqs.GIT_FIX, "darwin")
    assert "apt" in prereqs.fix_for("git", prereqs.GIT_FIX, "linux")
    assert "Windows" not in prereqs.fix_for("curl", prereqs.CURL_FIX, "darwin")
    assert prereqs.fix_for("hf", prereqs.HF_FIX, "linux").startswith("python3 -m pip install")
    assert prereqs.fix_for("par2", prereqs.PAR2_FIX, "darwin") == prereqs.PAR2_FIX


def test_linux_mount_points_show_in_the_folder_browser():
    present = {"/media/sam", "/mnt", "/run/user/1000/gvfs"}
    roots = fsbrowse._linux_mount_roots("sam", uid=1000, exists=present.__contains__)
    assert [(root["label"], root["path"]) for root in roots] == [
        ("Drives", "/media/sam"),
        ("/mnt", "/mnt"),
        ("Network shares", "/run/user/1000/gvfs"),
    ]
    assert fsbrowse._linux_mount_roots("", uid=1000, exists=lambda path: True)[0]["path"] == "/mnt"


def test_kdialog_is_used_when_zenity_is_missing(monkeypatch):
    monkeypatch.delenv("AI_ARCHIVE_NO_NATIVE_PICKER", raising=False)
    monkeypatch.setattr(fsbrowse, "in_container", lambda exists=None: False)
    monkeypatch.setattr(fsbrowse.sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(fsbrowse.shutil, "which", lambda name: "/usr/bin/kdialog" if name == "kdialog" else None)
    calls = []

    def run(argv, timeout, hide_window=False):
        calls.append(argv)
        return 0, "/media/sam/archive\n", ""

    monkeypatch.setattr(fsbrowse, "_run", run)
    assert fsbrowse.native_folder_dialog() == {"ok": True, "path": "/media/sam/archive", "fallback": False, "cancelled": False, "message": ""}
    assert calls[0][:2] == ["kdialog", "--getexistingdirectory"]
    monkeypatch.setattr(fsbrowse.shutil, "which", lambda name: None)
    assert fsbrowse.native_folder_dialog()["fallback"] is True


def test_sync_help_covers_cron_and_windows():
    assert SCHTASKS_EXAMPLE in SCHEDULE_HELP and CRON_EXAMPLE in SCHEDULE_HELP
    assert CRON_EXAMPLE.startswith("0 1 * * * ") and "-m app sync" in CRON_EXAMPLE


def test_command_route_takes_a_shell(client):
    item_id = client.get("/api/items").json()["items"][0]["id"]
    sh = client.get(f"/api/items/{item_id}/command", params={"shell": "sh"}).json()
    ps = client.get(f"/api/items/{item_id}/command", params={"shell": "powershell"}).json()
    assert sh["shell"] == "sh" and sh["command"].startswith("AI=")
    assert ps["shell"] == "powershell" and ps["command"].startswith("$AI = ")
    assert client.get(f"/api/items/{item_id}/command").json()["shell"] == default_shell()
    assert client.get("/api/meta").json()["shell"] == default_shell()


@pytest.mark.skipif(os.name == "nt", reason="start.sh is for macOS and Linux")
def test_start_sh_refuses_a_python_older_than_3_11(tmp_path):
    work = tmp_path / "src"
    work.mkdir()
    shutil.copy(ROOT / "start.sh", work / "start.sh")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    old = bin_dir / "python3"
    old.write_text("#!/bin/sh\nexit 1\n")  # answers the version check like Python 3.9 would
    old.chmod(0o755)
    for tool in ("dirname",):
        os.symlink(shutil.which(tool), bin_dir / tool)
    done = subprocess.run(
        [shutil.which("sh"), str(work / "start.sh")],
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": str(bin_dir), "HOME": str(tmp_path)},
    )
    assert done.returncode == 1
    assert "Python 3.11 or newer was not found." in done.stdout
    assert not (work / ".venv").exists()


@pytest.mark.skipif(os.name == "nt", reason="start.sh is for macOS and Linux")
def test_start_sh_is_executable_and_finds_a_new_python_first():
    text = (ROOT / "start.sh").read_text(encoding="utf-8")
    assert os.access(ROOT / "start.sh", os.X_OK)
    assert text.index("python3.13") < text.index("python3.12") < text.index("python3.11") < text.rindex(" python3;")
    assert sys.version_info >= (3, 11)


def test_files_the_os_writes_are_left_out_of_checksums(tmp_path):
    from app.hashing import generate_sums
    from app.manifest import _files_for
    from app.paths import is_os_junk

    model = tmp_path / "01-llms" / "tiny"
    (model / ".Spotlight-V100").mkdir(parents=True)
    (model / "weights.gguf").write_bytes(b"model")
    for junk in (".DS_Store", "Thumbs.db", "desktop.ini"):
        (model / junk).write_bytes(b"os")
    (model / "._weights.gguf").write_bytes(b"\x00\x05\x16\x07" + b"\x00" * 40)
    (model / ".Spotlight-V100" / "store.db").write_bytes(b"os")
    assert is_os_junk("a/b/.DS_Store") and is_os_junk("._x.safetensors") and is_os_junk(".Trashes/501/x")
    assert not is_os_junk("a/model.safetensors") and not is_os_junk(".gitattributes")
    result = generate_sums(model)
    assert result["count"] == 1
    assert (model / "SHA256SUMS").read_text(encoding="ascii").strip().endswith("  weights.gguf")
    rows = _files_for(tmp_path, "01-llms/tiny")
    assert [row["path"] for row in rows] == ["01-llms/tiny/weights.gguf"]


def test_a_real_file_named_dot_underscore_is_still_checked(tmp_path):
    from app.hashing import generate_sums
    from app.manifest import _files_for
    from app.paths import is_os_junk

    model = tmp_path / "01-llms" / "tiny"
    model.mkdir(parents=True)
    (model / "weights.gguf").write_bytes(b"model")
    (model / "._config.json").write_bytes(b'{"real": true}')
    (model / "._weights.gguf").write_bytes(b"\x00\x05\x16\x07rest")
    assert not is_os_junk("._config.json", model / "._config.json")
    assert is_os_junk("._weights.gguf", model / "._weights.gguf")
    assert generate_sums(model)["count"] == 2
    assert sorted(row["path"] for row in _files_for(tmp_path, "01-llms/tiny")) == ["01-llms/tiny/._config.json", "01-llms/tiny/weights.gguf"]
