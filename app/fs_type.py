"""Which file system holds a folder, so setup can warn before a 4 GB file fails on FAT32."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

FAT_LIMIT_BYTES = 4 * 1024 * 1024 * 1024 - 1
FAT_NAMES = {"vfat", "fat", "fat32", "msdos", "fat16", "fat12"}


def _existing(path: str) -> str:
    candidate = Path(path or ".")
    for _ in range(12):
        if candidate.exists():
            return str(candidate.resolve())
        if candidate.parent == candidate:
            break
        candidate = candidate.parent
    return str(candidate)


def _unescape(text: str) -> str:
    # /proc/mounts writes a space as \040, a tab as \011 and a backslash as \134.
    return text.replace("\\040", " ").replace("\\011", "\t").replace("\\134", "\\")


def from_mount_table(path: str, lines: list[tuple[str, str]]) -> str | None:
    """Longest mount point that holds the path. Lines are (mount point, type)."""
    best, best_type = "", None
    target = path.rstrip("/") + "/"
    for mount, kind in lines:
        point = mount.rstrip("/") + "/"
        if target.startswith(point) and len(point) > len(best):
            best, best_type = point, kind
    return best_type


def _linux(path: str, mounts_file: str = "/proc/mounts") -> str | None:
    try:
        with open(mounts_file, encoding="utf-8", errors="replace") as handle:
            rows = [line.split() for line in handle]
    except OSError:
        return None
    return from_mount_table(path, [(_unescape(row[1]), row[2]) for row in rows if len(row) >= 3])


def parse_mac_mount(output: str) -> list[tuple[str, str]]:
    """Lines look like: /dev/disk4s1 on /Volumes/USB (msdos, local, nodev)."""
    rows = []
    for line in output.splitlines():
        if " on " not in line or "(" not in line:
            continue
        rest = line.split(" on ", 1)[1]
        mount, _, kinds = rest.rpartition(" (")
        kind = kinds.split(",", 1)[0].strip(" )")
        if mount and kind:
            rows.append((mount, kind))
    return rows


def _mac(path: str) -> str | None:
    try:
        done = subprocess.run(["mount"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return from_mount_table(path, parse_mac_mount(done.stdout or ""))


def _windows(path: str) -> str | None:
    try:
        import ctypes

        root = os.path.splitdrive(path)[0]
        if root.startswith("\\\\"):
            parts = path.strip("\\").split("\\")
            root = "\\\\" + "\\".join(parts[:2]) if len(parts) >= 2 else root
        root = (root or path).rstrip("\\") + "\\"
        name = ctypes.create_unicode_buffer(64)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(ctypes.c_wchar_p(root), None, 0, None, None, None, name, len(name))
        return name.value if ok else None
    except Exception:
        return None


def file_system(path: str, platform: str | None = None) -> str | None:
    """The file system name in lower case, or None when it cannot be told."""
    platform = platform or sys.platform
    where = _existing(path)
    if platform.startswith("win"):
        kind = _windows(where)
    elif platform == "darwin":
        kind = _mac(where)
    else:
        kind = _linux(where)
    return kind.lower() if kind else None


def is_fat(kind: str | None) -> bool:
    return bool(kind) and kind.lower() in FAT_NAMES
