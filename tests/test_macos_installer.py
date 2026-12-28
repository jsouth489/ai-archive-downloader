"""packaging/macos/install-macos.sh: one script that installs the tools and the app on a Mac.

The script runs here against stand-in brew, pipx, git, uname and id commands that only log what
they were asked to do, so the test needs no Mac and no network. The real run happens on a macOS
runner in CI (the mac-installer job).
"""

import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from app.config import ROOT
from app.prereqs import HF_PACKAGES

SCRIPT = ROOT / "packaging" / "macos" / "install-macos.sh"
posix_only = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None, reason="runs the bash script with stand-in POSIX commands")


def test_script_text_rules():
    text = SCRIPT.read_text(encoding="utf-8")
    assert text.startswith("#!/bin/bash\n")
    assert "—" not in text and "–" not in text
    assert not re.search(r"^\s*sudo\b", text, re.M), "the script must never run sudo itself"
    for formula in ("python@3.13", "pipx", "git", "git-lfs", "aria2", "par2"):
        assert re.search(rf"BREW_FORMULAS=.*\b{re.escape(formula)}\b", text), formula
    for package in HF_PACKAGES:  # the same pins the Setup page installs
        assert f'"{package}"' in text, package
    # bash 3.2 on macOS has none of these
    for newer in ("mapfile", "readarray", "declare -A", ",,}", "^^}"):
        assert newer not in text, newer


def _fake(bin_dir: Path, name: str, body: str) -> None:
    path = bin_dir / name
    path.write_text("#!/bin/bash\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _world(tmp_path: Path) -> dict:
    home = tmp_path / "home"
    (home / "Downloads").mkdir(parents=True)
    fake = tmp_path / "fakebin"
    fake.mkdir()
    brew_prefix = tmp_path / "brew"
    python = brew_prefix / "opt" / "python@3.13" / "bin" / "python3.13"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/bash\n", encoding="utf-8")
    python.chmod(0o755)
    pipx_bin = home / ".local" / "bin"
    log = tmp_path / "calls.log"
    _fake(fake, "uname", 'echo Darwin\n')
    _fake(fake, "id", 'echo 501\n')
    _fake(fake, "git", f'echo "git $*" >> "{log}"\n')
    _fake(
        fake,
        "brew",
        f'''echo "brew $*" >> "{log}"
case "$1" in
  shellenv) ;;
  --prefix) if [ -n "${{2:-}}" ]; then echo "{brew_prefix}/opt/$2"; else echo "{brew_prefix}"; fi ;;
  list) exit 1 ;;
esac
''',
    )
    _fake(
        fake,
        "pipx",
        f'''echo "pipx $*" >> "{log}"
case "$1" in
  environment) echo "{pipx_bin}" ;;
  install)
    mkdir -p "{pipx_bin}"
    printf '#!/bin/bash\\nif [ "$1" = "--version" ]; then echo "offline-ai-archive 9.0.2"; exit 0; fi\\necho "app $*" >> "{log}"\\n' > "{pipx_bin}/offline-ai-archive"
    chmod 755 "{pipx_bin}/offline-ai-archive" ;;
  list) echo "offline-ai-archive 9.0.2" ;;
esac
''',
    )
    env = {"HOME": str(home), "PATH": f"{fake}:/usr/bin:/bin", "LANG": "C"}
    return {"home": home, "env": env, "log": log, "python": python, "brew_prefix": brew_prefix, "app_bin": pipx_bin / "offline-ai-archive"}


def _run(world: dict, script: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(script), *args], env=world["env"], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)


@posix_only
def test_install_from_wheel_sets_up_tools_app_and_launcher(tmp_path):
    world = _world(tmp_path)
    wheel = world["home"] / "Downloads" / "offline_ai_archive-9.0.2-py3-none-any.whl"
    wheel.write_bytes(b"wheel")
    script = tmp_path / "install-macos.sh"  # outside the source folder, as a download would be
    shutil.copy(SCRIPT, script)
    done = _run(world, script, "--yes", "--no-open")
    assert done.returncode == 0, done.stdout + done.stderr
    calls = world["log"].read_text(encoding="utf-8")
    assert "brew install python@3.13 pipx git git-lfs aria2 par2" in calls
    assert "git lfs install --skip-repo" in calls
    assert f"pipx install --force --python {world['python']} {wheel}" in calls
    inject = next(line for line in calls.splitlines() if line.startswith("pipx inject"))
    assert inject.startswith("pipx inject --force offline-ai-archive ")
    for package in HF_PACKAGES:
        assert package in inject
    assert "pywebview" in inject and "pystray" in inject and "Pillow" in inject

    app = world["home"] / "Applications" / "Offline AI Archive.app" / "Contents"
    info = plistlib.loads((app / "Info.plist").read_bytes())
    assert info["CFBundleExecutable"] == "launcher" and info["CFBundleShortVersionString"] == "9.0.2" and info["LSUIElement"] is False
    launcher = app / "MacOS" / "launcher"
    assert os.access(launcher, os.X_OK)
    assert subprocess.run(["bash", "-n", str(launcher)], check=False).returncode == 0

    # The launcher always hands over to the app, which checks what is on the port (tests/test_desktop.py),
    # and drops the -psn_ argument older macOS adds.
    assert "curl" not in launcher.read_text(encoding="utf-8")
    env = dict(world["env"], AI_ARCHIVE_PORT="9")
    started = subprocess.run([str(launcher), "-psn_0_1234", "--no-browser"], env=env, capture_output=True, text=True, timeout=30)
    assert started.returncode == 0, started.stderr
    assert "app --no-browser" in world["log"].read_text(encoding="utf-8")


@posix_only
@pytest.mark.parametrize(
    "saved_as",
    ["offline_ai_archive-9.0.2-py3-none-any.whl.zip", "offline_ai_archive-9.0.2-py3-none-any (1).whl", "offline_ai_archive-9.0.2-py3-none-any-1.whl"],
)
@pytest.mark.parametrize("by_option", [False, True])
def test_a_wheel_the_browser_renamed_installs_under_its_real_name(tmp_path, saved_as, by_option):
    world = _world(tmp_path)
    folder = tmp_path / "elsewhere" if by_option else world["home"] / "Downloads"
    folder.mkdir(exist_ok=True)
    saved = folder / saved_as
    saved.write_bytes(b"wheel bytes")
    fake = Path(world["env"]["PATH"].split(":")[0])
    body = (fake / "pipx").read_text(encoding="utf-8")
    copied = tmp_path / "installed.whl"
    (fake / "pipx").write_text(body.replace("  install)\n", f'  install)\n    cp "${{@: -1}}" "{copied}"\n'), encoding="utf-8")
    script = tmp_path / "install-macos.sh"
    shutil.copy(SCRIPT, script)
    done = _run(world, script, "--yes", "--no-open", "--no-app", *(["--wheel", str(saved)] if by_option else []))
    assert done.returncode == 0, done.stdout + done.stderr
    install = next(line for line in world["log"].read_text(encoding="utf-8").splitlines() if line.startswith("pipx install"))
    used = Path(install.split("python3.13 ", 1)[1])
    assert used.name == "offline_ai_archive-9.0.2-py3-none-any.whl"
    assert copied.read_bytes() == b"wheel bytes"
    assert not used.parent.exists(), "the copy is removed at the end"
    assert saved.exists()


@posix_only
def test_install_from_source_folder_uses_that_folder(tmp_path):
    world = _world(tmp_path)
    done = _run(world, SCRIPT, "--yes", "--no-open", "--no-app")
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"pipx install --force --python {world['python']} {ROOT}" in world["log"].read_text(encoding="utf-8")
    assert not (world["home"] / "Applications").exists()


@posix_only
def test_no_wheel_and_not_a_source_folder_explains_what_to_download(tmp_path):
    world = _world(tmp_path)
    script = tmp_path / "install-macos.sh"
    shutil.copy(SCRIPT, script)
    done = _run(world, script, "--yes")
    assert done.returncode == 1
    assert "offline_ai_archive-<version>-py3-none-any.whl" in done.stderr
    assert not world["log"].exists() or "brew install" not in world["log"].read_text(encoding="utf-8")


@posix_only
def test_uninstall_removes_app_and_keeps_data(tmp_path):
    world = _world(tmp_path)
    app = world["home"] / "Applications" / "Offline AI Archive.app"
    (app / "Contents").mkdir(parents=True)
    data = world["home"] / "Library" / "Application Support" / "Offline AI Archive"
    data.mkdir(parents=True)
    done = _run(world, SCRIPT, "--uninstall")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "pipx uninstall offline-ai-archive" in world["log"].read_text(encoding="utf-8")
    assert not app.exists() and data.exists()


@posix_only
def test_refuses_linux(tmp_path):
    world = _world(tmp_path)
    _fake(Path(world["env"]["PATH"].split(":")[0]), "uname", "echo Linux\n")
    done = _run(world, SCRIPT, "--yes")
    assert done.returncode == 1 and "for macOS" in done.stderr
