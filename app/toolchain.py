"""Copy vendor installers that were downloaded by hand into the archive, with hashes.

The app only copies bytes. It never runs, opens or unpacks an installer.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from urllib.parse import urlparse

from app.paths import join_path

INSTALLER_ROOT = "10-glue/installers"
# Items whose capture is a whole folder (the Visual Studio Build Tools offline layout).
FOLDER_CAPTURE_IDS = frozenset({"s10-006"})
CHUNK = 1024 * 1024
SUMS_NAME = "SHA256SUMS"


class CaptureError(Exception):
    pass


def _clean_source(path_text: str) -> Path:
    text = (path_text or "").strip().strip('"')
    if not text or "\n" in text or "\r" in text or "\0" in text:
        raise CaptureError("Give the full path of the installer you downloaded.")
    parts = text.replace("\\", "/").split("/")
    if any(part == ".." for part in parts):
        raise CaptureError("The path cannot contain .. segments.")
    path = Path(os.path.expanduser(text))
    if not path.is_absolute():
        raise CaptureError("Give the full path of the installer, starting from the drive or root.")
    if path.is_symlink():
        raise CaptureError("Pick the installer itself, not a shortcut or link to it.")
    if not path.exists():
        raise CaptureError("Nothing is at that path.")
    return path


def _copy_file(source: Path, dest: Path) -> tuple[str, int]:
    """Copy through a .partial file and rename, hashing as it goes."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".partial")
    digest = hashlib.sha256()
    size = 0
    try:
        with source.open("rb") as src, partial.open("wb") as out:
            while True:
                chunk = src.read(CHUNK)
                if not chunk:
                    break
                digest.update(chunk)
                out.write(chunk)
                size += len(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.replace(partial, dest)
    except OSError:
        partial.unlink(missing_ok=True)
        raise
    return digest.hexdigest(), size


def _copy_folder(source: Path, dest: Path) -> tuple[str, int, int]:
    lines = []
    total = 0
    count = 0
    for path in sorted(source.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(source).as_posix()
        sha, size = _copy_file(path, dest / rel)
        lines.append(f"{sha}  {rel}")
        total += size
        count += 1
    if not count:
        raise CaptureError("That folder has no files in it.")
    sums = "\n".join(lines) + "\n"
    (dest / SUMS_NAME).write_text(sums, encoding="utf-8")
    return hashlib.sha256(sums.encode("utf-8")).hexdigest(), total, count


def capture(item: dict, source_text: str, base_dir: str) -> dict:
    """Copy one installer (or the layout folder) into 10-glue/installers/<id>/ and return the record fields."""
    if item.get("method") != "manual":
        raise CaptureError("Only manual installs are captured this way. The queue downloads the rest.")
    source = _clean_source(source_text)
    folder_ok = item["id"] in FOLDER_CAPTURE_IDS
    if source.is_dir() and not folder_ok:
        raise CaptureError("Pick the installer file, not a folder.")
    if source.is_file() and folder_ok:
        raise CaptureError("Pick the layout folder that the layout command made, not one file.")
    name = source.name
    if not name or name.startswith("."):
        raise CaptureError("The installer needs a normal file name.")
    rel = f"{INSTALLER_ROOT}/{item['id']}/{name}"
    dest = Path(join_path(base_dir, rel))
    try:
        if source.resolve() == dest.resolve():
            raise CaptureError("That file is already the archived copy.")
    except OSError:
        pass
    try:
        if source.is_dir():
            sha, size, count = _copy_folder(source, dest)
        else:
            sha, size = _copy_file(source, dest)
            count = 1
    except OSError as exc:
        raise CaptureError(f"The copy could not be finished: {exc}") from exc
    return {"captured_relpath": rel, "captured_sha256": sha, "captured_bytes": size, "captured_files": count}


def url_override_problem(url: str | None) -> str | None:
    if url in (None, ""):
        return None
    text = str(url).strip()
    if text.startswith("-") or any(ch.isspace() for ch in text):
        return "The download URL cannot start with a dash or contain spaces."
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return "The download URL must be an http or https address."
    return None
