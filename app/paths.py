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
