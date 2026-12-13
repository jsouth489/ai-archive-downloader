"""Safe directory browser for choosing the archive folder."""

from __future__ import annotations

import os
import shutil
import string
import subprocess
import sys
from pathlib import Path


def _linux_mount_roots(user: str, uid: int | None = None, exists=os.path.isdir) -> list[dict]:
    """Where Linux desktops mount USB drives and shares, so they show up without typing a path."""
    uid = (os.getuid() if hasattr(os, "getuid") else 0) if uid is None else uid
    candidates = [("mnt", "/mnt", "/mnt"), ("gvfs", "Network shares", f"/run/user/{uid}/gvfs")]
    if user:
        candidates[:0] = [("media", "Drives", f"/media/{user}"), ("run-media", "Drives", f"/run/media/{user}")]
    roots: list[dict] = []
    for ident, label, path in candidates:
        if exists(path) and not any(root["label"] == label for root in roots):
            roots.append({"id": ident, "label": label, "path": path})
    return roots


def folder_roots(nas_path: str | None = None) -> list[dict]:
    home = Path.home()
    roots = [
        {"id": "home", "label": "Home", "path": str(home)},
        {"id": "desktop", "label": "Desktop", "path": str(home / "Desktop")},
        {"id": "downloads", "label": "Downloads", "path": str(home / "Downloads")},
    ]
    if sys.platform == "darwin":
        roots.append({"id": "volumes", "label": "Volumes", "path": "/Volumes"})
    if sys.platform.startswith("linux"):
        roots.extend(_linux_mount_roots(os.environ.get("USER") or home.name))
    if sys.platform == "win32":
        for letter in string.ascii_uppercase:
            drive = f"{letter}:\\"
            if Path(drive).exists():
                roots.append({"id": f"drive-{letter}", "label": drive, "path": drive})
        roots.append({"id": "unc", "label": "UNC", "path": "\\\\"})
    if nas_path:
        roots.append({"id": "nas", "label": "NAS archive", "path": nas_path})
    return roots


def _breadcrumbs(path: str) -> list[dict]:
    raw = path.replace("/", "\\") if path.startswith("\\\\") else path
    if raw.startswith("\\\\"):
        parts = [part for part in raw.split("\\") if part]
        crumbs = [{"name": "Network", "path": "\\\\"}]
        built = "\\\\"
        for part in parts:
            built = built.rstrip("\\") + "\\" + part
            crumbs.append({"name": part, "path": built})
        return crumbs
    current = Path(path)
    chain = []
    cursor = current
    while True:
        chain.append(cursor)
        if cursor.parent == cursor:
            break
        cursor = cursor.parent
    chain.reverse()
    return [{"name": part.name or str(part), "path": str(part)} for part in chain]


def browse(path: str, query: str = "", nas_path: str | None = None, limit: int = 400) -> dict:
    roots = folder_roots(nas_path)
    chosen = (path or "").strip()
    if not chosen:
        dirs = []
        needle = (query or "").strip().lower()
        for root in roots:
            if needle and needle not in root["label"].lower() and needle not in root["path"].lower():
                continue
            dirs.append({"name": root["label"], "path": root["path"]})
        return {
            "path": "",
            "parent": None,
            "breadcrumbs": [],
            "roots": roots,
            "free_bytes": None,
            "dirs": dirs,
            "truncated": False,
        }
    if chosen == "\\\\":
        return {
            "path": chosen,
            "parent": "",
            "breadcrumbs": _breadcrumbs(chosen),
            "roots": roots,
            "free_bytes": None,
            "dirs": [root for root in roots if root["id"] == "nas"],
            "truncated": False,
        }
    folder = Path(chosen).expanduser()
    try:
        folder = folder.resolve()
    except OSError as exc:
        raise ValueError(f"Cannot open that folder: {exc}") from exc
    if not folder.exists() or not folder.is_dir():
        raise ValueError("That path is not a folder.")
    needle = (query or "").strip().lower()
    found = []
    truncated = False
    try:
        children = sorted(folder.iterdir(), key=lambda item: item.name.lower())
    except OSError as exc:
        raise ValueError(f"Cannot list that folder: {exc}") from exc
    for child in children:
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        if needle and needle not in child.name.lower():
            continue
        found.append({"name": child.name, "path": str(child)})
        if len(found) >= limit:
            truncated = True
            break
    free = None
    try:
        free = int(shutil.disk_usage(folder).free)
    except OSError:
        free = None
    parent = None if folder.parent == folder else str(folder.parent)
    return {
        "path": str(folder),
        "parent": parent,
        "breadcrumbs": _breadcrumbs(str(folder)),
        "roots": roots,
        "free_bytes": free,
        "dirs": found,
        "truncated": truncated,
    }


def make_subdir(path: str, name: str) -> str:
    folder = Path(path).expanduser()
    try:
        folder = folder.resolve()
    except OSError as exc:
        raise ValueError(f"Cannot open that folder: {exc}") from exc
    if not folder.is_dir():
        raise ValueError("Pick an existing folder first.")
    cleaned = (name or "").strip().replace("\\", "").replace("/", "")
    if not cleaned or cleaned in {".", ".."} or ".." in cleaned:
        raise ValueError("Enter a folder name.")
    if any(char in cleaned for char in '<>:"|?*'):
        raise ValueError("That folder name has characters this system rejects.")
    target = folder / cleaned
    target.mkdir(parents=False, exist_ok=True)
    return str(target)


def native_folder_dialog() -> dict:
    """Open the OS folder dialog. Headless machines get a fallback flag."""
    if sys.platform == "darwin":
        if not shutil.which("osascript"):
            return _fallback("osascript is not available. Use the folder browser.")
        code, out, err = _run(["osascript", "-e", 'POSIX path of (choose folder with prompt "Choose the archive folder")'], timeout=180)
        if code != 0:
            return _fallback(err.strip() or "The macOS folder dialog was closed.")
        return {"ok": True, "path": out.strip(), "fallback": False, "message": ""}
    if sys.platform == "win32":
        script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$dialog = New-Object System.Windows.Forms.FolderBrowserDialog; "
            "$dialog.Description = 'Choose the archive folder'; "
            "if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { $dialog.SelectedPath }"
        )
        code, out, err = _run(["powershell", "-NoProfile", "-STA", "-Command", script], timeout=180)
        if code != 0 or not out.strip():
            return _fallback(err.strip() or "The Windows folder dialog was closed.")
        return {"ok": True, "path": out.strip(), "fallback": False, "message": ""}
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return _fallback("No desktop session is available. Use the folder browser.")
    if shutil.which("zenity"):
        code, out, err = _run(["zenity", "--file-selection", "--directory", "--title=Choose the archive folder"], timeout=180)
        if code != 0 or not out.strip():
            return _fallback(err.strip() or "The folder dialog was closed.")
        return {"ok": True, "path": out.strip(), "fallback": False, "message": ""}
    if shutil.which("kdialog"):
        code, out, err = _run(["kdialog", "--getexistingdirectory", str(Path.home()), "--title", "Choose the archive folder"], timeout=180)
        if code != 0 or not out.strip():
            return _fallback(err.strip() or "The folder dialog was closed.")
        return {"ok": True, "path": out.strip(), "fallback": False, "message": ""}
    return _fallback("No folder dialog (zenity or kdialog) is installed. Use the folder browser.")


def _fallback(message: str) -> dict:
    return {"ok": False, "path": "", "fallback": True, "message": message}


def _run(argv: list[str], timeout: int) -> tuple[int, str, str]:
    try:
        completed = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)
    return completed.returncode, completed.stdout or "", completed.stderr or ""
