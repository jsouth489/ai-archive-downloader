"""SHA256SUMS generation and verification for a folder on the NAS."""

from __future__ import annotations

import hashlib
from pathlib import Path

from app.paths import is_os_junk

SKIP_NAMES = {
    "SHA256SUMS",
    "SHA256SUMS-INDEX.txt",
    "_archive_state.json",
    "_archive_state.json.bak",
    "_archive_state.json.tmp",
    "_archive_lock.json",
    "custom_items.json",
}


def _skipped(path: Path) -> bool:
    name = path.name
    if ".logs" in path.parts:
        return True  # download logs on the archive are not part of any model
    if ".parity" in path.parts:
        return True  # repair files protect the model files and are not part of them
    if is_os_junk(path):
        return True  # .DS_Store, ._name and the like, written by the OS, not part of any model
    if name in SKIP_NAMES:
        return True
    if name.endswith((".partial", ".partial.validator", ".download-complete.json")):
        return True
    if name.endswith(".tmp") or name.endswith(".damaged"):
        return True
    return False


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _iter_files(folder: Path) -> list[Path]:
    files = []
    for path in folder.rglob("*"):
        if path.is_file() and not _skipped(path):
            files.append(path)
    files.sort(key=lambda item: item.relative_to(folder).as_posix())
    return files


def generate_sums(folder: Path, root: Path | None = None) -> dict:
    if not folder.exists() or not folder.is_dir():
        raise FileNotFoundError(f"folder does not exist: {folder}")
    lines = []
    for path in _iter_files(folder):
        rel = path.relative_to(folder).as_posix()
        lines.append(f"{_hash_file(path)}  {rel}")
    target = folder / "SHA256SUMS"
    target.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="ascii")
    index = _update_index(folder, root)
    return {"file": str(target), "count": len(lines), "index": str(index) if index else None}


def verify_sums(folder: Path) -> dict:
    sums = folder / "SHA256SUMS"
    if not sums.exists():
        raise FileNotFoundError("SHA256SUMS is missing. Generate it first.")
    missing = []
    changed = []
    checked = 0
    for line in sums.read_text(encoding="ascii").splitlines():
        if not line.strip():
            continue
        digest, rel = line.split("  ", 1)
        checked += 1
        path = folder.joinpath(*rel.split("/"))
        if not path.exists():
            missing.append(rel)
            continue
        if _hash_file(path) != digest.lower():
            changed.append(rel)
    return {
        "ok": not missing and not changed,
        "checked": checked,
        "missing": missing,
        "changed": changed,
    }


def _update_index(folder: Path, root: Path | None = None) -> Path | None:
    """Write SHA256SUMS-INDEX.txt in the archive root.

    The index hashes each per-folder SHA256SUMS file. Pass the archive root; without
    it the folder's parent is used. Nothing is written outside the root.
    """
    root = root or folder.parent
    if not root.exists():
        return None
    try:
        folder.resolve().relative_to(root.resolve())
    except ValueError:
        return None
    rows = []
    for sums in sorted(root.rglob("SHA256SUMS")):
        if not sums.is_file():
            continue
        rel = sums.relative_to(root).as_posix()
        rows.append(f"{_hash_file(sums)}  {rel}")
    index = root / "SHA256SUMS-INDEX.txt"
    index.write_text("\n".join(rows) + ("\n" if rows else ""), encoding="ascii")
    return index
