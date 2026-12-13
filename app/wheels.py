"""Wheel captures pinned to one Python version and platform, with a hash lock file.

The lock is what a later offline `pip install --no-index --find-links` trusts.
"""

from __future__ import annotations

import re
from pathlib import Path

from app.dedupe import sha256_file
from app.util import atomic_write_json

LOCK_NAME = "WHEELS.lock.json"
PLATFORMS = ("win_amd64", "manylinux2014_x86_64", "macosx_11_0_arm64", "macosx_10_9_x86_64")
PYTHONS = ("3.10", "3.11", "3.12", "3.13")
DEFAULT_PYTHON = "3.12"
DEFAULT_PLATFORM = "win_amd64"

_WHEEL = re.compile(r"^(?P<name>[^-]+)-(?P<version>[^-]+)(?:-\d[^-]*)?-(?P<python>[^-]+)-(?P<abi>[^-]+)-(?P<platform>[^-]+)\.whl$")


def pip_target_args(python: str | None, platform: str | None) -> list[str]:
    """The pip download flags that fix the target, so this machine's own platform is never used."""
    version = python if python in PYTHONS else DEFAULT_PYTHON
    plat = platform if platform in PLATFORMS else DEFAULT_PLATFORM
    return ["--python-version", version, "--platform", plat, "--implementation", "cp", "--only-binary=:all:"]


def parse_wheel(filename: str) -> dict | None:
    match = _WHEEL.match(filename)
    if not match:
        return None
    return {
        "name": match.group("name").replace("_", "-").lower(),
        "version": match.group("version"),
        "python_tag": match.group("python"),
        "abi_tag": match.group("abi"),
        "platform_tag": match.group("platform"),
    }


def build_lock(folder: str | Path, python: str | None, platform: str | None) -> dict:
    root = Path(folder)
    wheels = []
    for path in sorted(root.glob("*.whl")):
        info = parse_wheel(path.name)
        if info is None:
            continue
        wheels.append({**info, "filename": path.name, "sha256": sha256_file(path), "size": path.stat().st_size})
    return {
        "schema": 1,
        "python": python if python in PYTHONS else DEFAULT_PYTHON,
        "platform": platform if platform in PLATFORMS else DEFAULT_PLATFORM,
        "wheels": wheels,
    }


def write_lock(folder: str | Path, python: str | None, platform: str | None) -> dict:
    lock = build_lock(folder, python, platform)
    atomic_write_json(Path(folder) / LOCK_NAME, lock)
    return lock


def check_lock(folder: str | Path) -> dict:
    """Compare the wheels on disk with the lock: missing, changed and extra files."""
    import json

    root = Path(folder)
    try:
        lock = json.loads((root / LOCK_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"ok": False, "error": "No readable wheel lock file in this folder."}
    missing, changed = [], []
    listed = set()
    for row in lock.get("wheels") or []:
        name = str(row.get("filename") or "")
        listed.add(name)
        path = root / name
        if not path.is_file():
            missing.append(name)
        elif sha256_file(path) != row.get("sha256"):
            changed.append(name)
    extra = sorted(p.name for p in root.glob("*.whl") if p.name not in listed)
    return {"ok": not missing and not changed, "missing": missing, "changed": changed, "extra": extra}
