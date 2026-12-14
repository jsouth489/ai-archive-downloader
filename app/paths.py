"""Windows, UNC, and local path helpers.

The archive lives in a local folder or on a NAS path such as ``\\\\nas\\share\\AI Archive``.
Those strings are not pathlib-friendly on every OS, so UNC paths stay as strings.
"""

from __future__ import annotations

import os
import re

_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL"}


def is_unc(path: str) -> bool:
    normalized = (path or "").replace("/", "\\")
    return normalized.startswith("\\\\") and not normalized.startswith("\\\\\\")


def join_path(base: str, rel: str) -> str:
    """Join a relative archive path onto a base directory.

    ``rel`` uses forward slashes. ``..`` is rejected.
    """
    rel_norm = (rel or "").replace("\\", "/").strip("/")
    parts = [part for part in rel_norm.split("/") if part and part != "."]
    if any(part == ".." for part in parts):
        raise ValueError("path traversal is not allowed")
    if is_unc(base) or "\\" in (base or ""):
        root = (base or "").rstrip("\\/")
        if not parts:
            return root
        return root + "\\" + "\\".join(parts)
    if not parts:
        return base
    return os.path.join(base, *parts)


LONG_PATH_LIMIT = 240
_LOCAL_PREFIX = "\\\\?\\"
_UNC_PREFIX = "\\\\?\\UNC\\"


def long_path(path: str, nt: bool | None = None) -> str:
    r"""The form Windows file calls need for a path past the old 260 character limit.

    Local paths get the \\?\ prefix and shares get \\?\UNC\. Other systems, short paths and
    paths that already carry the prefix come back unchanged. Only file I/O uses this form.
    The UI and stored relative paths keep the plain form.
    """
    text = str(path or "")
    windows = os.name == "nt" if nt is None else nt
    if not windows or len(text) <= LONG_PATH_LIMIT or text.startswith(_LOCAL_PREFIX):
        return text
    normalized = text.replace("/", "\\")
    if is_unc(normalized):
        return _UNC_PREFIX + normalized.lstrip("\\")
    return _LOCAL_PREFIX + normalized


def display_path(path: str) -> str:
    """Drop a long-path prefix so people see the path they typed."""
    text = str(path or "")
    if text.startswith(_UNC_PREFIX):
        return "\\\\" + text[len(_UNC_PREFIX):]
    if text.startswith(_LOCAL_PREFIX):
        return text[len(_LOCAL_PREFIX):]
    return text


def sanitize_segment(name: str, fallback: str = "item") -> str:
    cleaned = _INVALID.sub("-", name or "").strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)
    upper = cleaned.upper()
    if not cleaned or upper in _RESERVED or re.fullmatch(r"(COM|LPT)[0-9]", upper or ""):
        cleaned = fallback
    return cleaned[:80]


def windows_quote(path: str) -> str:
    return '"' + path.replace('"', "") + '"'


def ai_relative(relpath: str) -> str:
    """PowerShell fragment ``"$AI\\suite\\leaf"`` for a catalog relative path."""
    windows = (relpath or "").replace("/", "\\").lstrip("\\")
    return '"$AI\\' + windows + '"'


def resolve_under(base: str, rel: str) -> str:
    """Resolve ``rel`` and prove it stays inside ``base``."""
    from pathlib import Path

    target = join_path(base, rel)
    if is_unc(base):
        root = base.rstrip("\\/")
        norm_target = target.replace("/", "\\")
        norm_root = root.replace("/", "\\")
        if norm_target != norm_root and not norm_target.startswith(norm_root + "\\"):
            raise ValueError("path is outside the archive")
        return target
    root_path = Path(base).resolve()
    target_path = Path(target).resolve()
    if target_path != root_path and root_path not in target_path.parents:
        raise ValueError("path is outside the archive")
    return str(target_path)


def looks_like_file(relpath: str) -> bool:
    name = (relpath or "").replace("\\", "/").rstrip("/").split("/")[-1]
    return "." in name and not name.startswith(".")


# Files the operating system writes into folders on its own: Finder's .DS_Store and the ._name
# AppleDouble copies macOS leaves on SMB shares and exFAT drives, Spotlight and Trash folders, and
# Windows Explorer's Thumbs.db and desktop.ini. They are never part of a model, so the checksum
# files, the manifest and the scrub leave them out, and a Mac browsing the archive cannot make it fail.
OS_JUNK_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini", ".localized"}
OS_JUNK_DIRS = {".Spotlight-V100", ".Trashes", ".fseventsd", ".TemporaryItems", ".AppleDouble", ".AppleDB", ".AppleDesktop", "$RECYCLE.BIN"}


APPLE_DOUBLE_MAGIC = (b"\x00\x05\x16\x07", b"\x00\x05\x16\x00")  # AppleDouble and AppleSingle headers


def _is_apple_double(path) -> bool | None:
    """True or False for a file on disk, None when it cannot be read."""
    try:
        with open(path, "rb") as handle:
            return handle.read(4) in APPLE_DOUBLE_MAGIC
    except OSError:
        return None


def is_os_junk(path, real=None) -> bool:
    """True for a file the OS made by itself, or anything inside an OS bookkeeping folder.

    A ``._name`` file counts only when its header shows it is the Mac's AppleDouble sidecar.
    ``real`` is the file on disk when ``path`` is a relative name. Without a readable file
    the name alone decides, as before.
    """
    from pathlib import Path, PurePath

    parts = PurePath(path).parts
    if not parts:
        return False
    name = parts[-1]
    if name in OS_JUNK_NAMES:
        return True
    if name.startswith("._"):
        target = real if real is not None else (path if Path(path).is_file() else None)
        verdict = _is_apple_double(target) if target is not None else None
        return True if verdict is None else verdict
    return any(part in OS_JUNK_DIRS for part in parts[:-1])
