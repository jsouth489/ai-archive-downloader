"""Space an item takes, and removing an item's files or the files upstream dropped.

Every delete stays inside the item's own folder under the archive, never follows a link,
and refuses when another catalog item owns the same file or folder. Nested items, such as
a source tree and the release zips stored inside it, can be deleted separately.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
import time
from pathlib import Path

from app.paths import join_path

SIDE_SUFFIXES = (".partial", ".partial.validator", ".download-complete.json")
SPACE_SECONDS = 5.0


class ItemFilesError(ValueError):
    pass


def _target(base_dir: str, item: dict) -> Path:
    rel = (item.get("relpath") or "").replace("\\", "/").strip("/")
    if not rel:
        raise ItemFilesError("This item has no folder in the archive.")
    try:
        target = Path(join_path(base_dir, rel))
    except ValueError as exc:
        raise ItemFilesError("This item's folder name is not safe to use.") from exc
    base = Path(base_dir).resolve()
    resolved = target.resolve() if target.exists() else target.parent.resolve() / target.name
    if resolved == base or base not in resolved.parents:
        raise ItemFilesError("This item's folder is not inside the archive folder.")
    return target


def item_space(base_dir: str, item: dict, seconds: float = SPACE_SECONDS) -> dict:
    """Bytes and files on disk for one item. measured is False when the time ran out."""
    try:
        target = _target(base_dir, item)
    except ItemFilesError:
        return {"bytes": 0, "files": 0, "measured": True, "exists": False, "path": ""}
    deadline = time.monotonic() + seconds
    total = files = 0
    try:
        for side in SIDE_SUFFIXES:
            extra = Path(str(target) + side)
            if extra.is_file():
                total += extra.stat().st_size
        if target.is_file():
            return {"bytes": total + target.stat().st_size, "files": 1, "measured": True, "exists": True, "path": str(target)}
        if not target.is_dir():
            return {"bytes": total, "files": 0, "measured": True, "exists": False, "path": str(target)}
        for current, dirs, names in os.walk(target):
            dirs[:] = [name for name in dirs if not os.path.islink(os.path.join(current, name))]
            for name in names:
                if time.monotonic() > deadline:
                    return {"bytes": total, "files": files, "measured": False, "exists": True, "path": str(target)}
                path = os.path.join(current, name)
                try:
                    info = os.lstat(path)
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    total += info.st_size
                    files += 1
    except OSError:
        return {"bytes": total, "files": files, "measured": False, "exists": True, "path": str(target)}
    return {"bytes": total, "files": files, "measured": True, "exists": True, "path": str(target)}


def archive_usage(base_dir: str, seconds: float = 8.0) -> dict:
    """Bytes used by the archive folder, plus free space on that drive."""
    import shutil

    root = Path(base_dir)
    used = 0
    files = 0
    measured = True
    deadline = time.monotonic() + seconds
    if root.is_dir():
        for current, dirs, names in os.walk(root):
            dirs[:] = [name for name in dirs if not os.path.islink(os.path.join(current, name))]
            for name in names:
                if time.monotonic() > deadline:
                    measured = False
                    break
                path = os.path.join(current, name)
                try:
                    info = os.lstat(path)
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    used += info.st_size
                    files += 1
            if not measured:
                break
    free = None
    try:
        if root.exists():
            free = int(shutil.disk_usage(root).free)
        elif root.parent.exists():
            free = int(shutil.disk_usage(root.parent).free)
    except OSError:
        free = None
    return {"path": str(root), "used_bytes": used, "files": files, "free_bytes": free, "measured": measured}


def delete_preview(base_dir: str, item: dict) -> dict:
    space = item_space(base_dir, item, seconds=8)
    return {
        "id": item.get("id"),
        "name": item.get("name") or item.get("id"),
        "path": space.get("path") or "",
        "bytes": int(space.get("bytes") or 0),
        "files": int(space.get("files") or 0),
        "exists": bool(space.get("exists")),
    }


def _relpath(item: dict) -> str:
    return (item.get("relpath") or "").replace("\\", "/").strip("/")


def sharing_items(item: dict, items: list[dict]) -> list[dict]:
    """Other items that own the same file or folder."""
    mine = _relpath(item)
    out = []
    for other in items:
        if other.get("id") == item.get("id"):
            continue
        theirs = _relpath(other)
        if theirs and theirs == mine:
            out.append(other)
    return out


def nested_items(item: dict, items: list[dict]) -> list[dict]:
    """Other items whose path sits strictly inside this item's folder."""
    mine = _relpath(item)
    out = []
    if not mine:
        return out
    for other in items:
        if other.get("id") == item.get("id"):
            continue
        theirs = _relpath(other)
        if theirs.startswith(mine + "/"):
            out.append(other)
    return out


def _protected_paths(base_dir: str, children: list[dict]) -> list[Path]:
    paths: list[Path] = []
    for child in children:
        try:
            target = _target(base_dir, child)
        except ItemFilesError:
            continue
        paths.append(target)
        for side in SIDE_SUFFIXES:
            paths.append(Path(str(target) + side))
    return paths


def _norm(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _is_protected(path: Path | str, protected: list[Path]) -> bool:
    current = _norm(path)
    for root in protected:
        owned = _norm(root)
        if current == owned or current.startswith(owned + os.sep):
            return True
    return False


def _inside_archive(base_dir: str, path: Path) -> bool:
    base = _norm(Path(base_dir).resolve())
    current = _norm(path)
    return current == base or current.startswith(base + os.sep)


def _unlink_owned(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        try:
            os.chmod(path, stat.S_IWRITE)
            path.unlink()
        except OSError:
            try:
                path.rmdir()
            except OSError:
                pass


def owned_space(base_dir: str, item: dict, items: list[dict], seconds: float = SPACE_SECONDS) -> dict:
    """Bytes and files this item owns, leaving nested child items out of the count."""
    children = nested_items(item, items)
    if not children:
        return item_space(base_dir, item, seconds=seconds)
    try:
        target = _target(base_dir, item)
    except ItemFilesError:
        return {"bytes": 0, "files": 0, "measured": True, "exists": False}
    protected = _protected_paths(base_dir, children)
    deadline = time.monotonic() + seconds
    total = files = 0
    try:
        for side in SIDE_SUFFIXES:
            extra = Path(str(target) + side)
            if extra.is_file() and not extra.is_symlink():
                total += extra.stat().st_size
        if target.is_file() and not target.is_symlink():
            return {"bytes": total + target.stat().st_size, "files": 1, "measured": True, "exists": True}
        if not target.is_dir() or target.is_symlink():
            return {"bytes": total, "files": 0, "measured": True, "exists": target.exists()}
        for current, dirs, names in os.walk(target, followlinks=False):
            dirs[:] = [
                name
                for name in dirs
                if not os.path.islink(os.path.join(current, name)) and not _is_protected(os.path.join(current, name), protected)
            ]
            for name in names:
                if time.monotonic() > deadline:
                    return {"bytes": total, "files": files, "measured": False, "exists": True}
                path = os.path.join(current, name)
                if _is_protected(path, protected):
                    continue
                try:
                    info = os.lstat(path)
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    total += info.st_size
                    files += 1
    except OSError:
        return {"bytes": total, "files": files, "measured": False, "exists": True}
    return {"bytes": total, "files": files, "measured": True, "exists": True}


def _delete_owned_tree(base_dir: str, target: Path, protected: list[Path]) -> None:
    if not target.is_dir() or target.is_symlink():
        return
    for current, dirs, names in os.walk(target, topdown=True, followlinks=False):
        current_path = Path(current)
        if not _inside_archive(base_dir, current_path):
            dirs[:] = []
            continue
        kept = []
        for name in dirs:
            child = current_path / name
            if _is_protected(child, protected):
                continue
            if child.is_symlink():
                if _inside_archive(base_dir, child):
                    _unlink_owned(child)
                continue
            kept.append(name)
        dirs[:] = kept
        for name in names:
            path = current_path / name
            if _is_protected(path, protected) or not _inside_archive(base_dir, path):
                continue
            _unlink_owned(path)
    for current, _dirs, _names in os.walk(target, topdown=False, followlinks=False):
        current_path = Path(current)
        if current_path == target or _is_protected(current_path, protected):
            continue
        if not _inside_archive(base_dir, current_path):
            continue
        try:
            next(current_path.iterdir())
        except StopIteration:
            try:
                current_path.rmdir()
            except OSError:
                pass
        except OSError:
            pass
    try:
        next(target.iterdir())
    except StopIteration:
        try:
            target.rmdir()
        except OSError:
            pass
    except OSError:
        pass


def _writable_then_retry(function, path, _excinfo):
    # Windows marks git objects read-only, which stops a plain delete.
    try:
        os.chmod(path, stat.S_IWRITE)
        function(path)
    except OSError:
        pass


def delete_item_files(base_dir: str, item: dict, items: list[dict]) -> dict:
    target = _target(base_dir, item)
    shared = sharing_items(item, items)
    if shared:
        names = ", ".join(str(row.get("name") or row.get("id")) for row in shared[:3])
        raise ItemFilesError(f"Other items keep files in the same folder ({names}), so this folder was left alone.")
    children = nested_items(item, items)
    space = owned_space(base_dir, item, items, seconds=30)
    if target.is_symlink():
        raise ItemFilesError("This item's folder is a link, so it was left alone. Remove the link yourself.")
    if children and target.is_dir():
        _delete_owned_tree(base_dir, target, _protected_paths(base_dir, children))
    elif target.is_dir():
        if sys.version_info >= (3, 12):
            shutil.rmtree(target, onexc=_writable_then_retry)
        else:  # pragma: no cover - Python 3.11
            shutil.rmtree(target, onerror=_writable_then_retry)
    elif target.is_file():
        target.unlink()
    for side in SIDE_SUFFIXES:
        extra = Path(str(target) + side)
        if extra.is_file() and not extra.is_symlink():
            extra.unlink()
        elif extra.is_symlink():
            extra.unlink()
    if target.exists() and not children:
        raise ItemFilesError("Some files could not be deleted. They may be open in another program.")
    if children and target.exists():
        leftover = False
        protected = _protected_paths(base_dir, children)
        if target.is_dir():
            for current, dirs, names in os.walk(target, followlinks=False):
                dirs[:] = [name for name in dirs if not os.path.islink(os.path.join(current, name))]
                for name in names:
                    path = Path(current) / name
                    if not _is_protected(path, protected) and not path.is_symlink():
                        leftover = True
                        break
                if leftover:
                    break
        elif not _is_protected(target, protected):
            leftover = True
        if leftover:
            raise ItemFilesError("Some files could not be deleted. They may be open in another program.")
    return {"freed_bytes": space["bytes"], "files": space["files"]}


def prune_files(base_dir: str, item: dict, paths: list[str], allowed: set[str]) -> dict:
    """Delete files upstream removed. Only paths in allowed, inside the item's folder."""
    target = _target(base_dir, item)
    if not target.is_dir():
        raise ItemFilesError("This item is a single file, so there is nothing to prune.")
    root = target.resolve()
    freed = removed = 0
    skipped = []
    for rel in paths:
        clean = str(rel or "").replace("\\", "/").strip("/")
        if clean not in allowed:
            skipped.append(clean)
            continue
        try:
            path = Path(join_path(str(target), clean))
        except ValueError:
            skipped.append(clean)
            continue
        if path.is_symlink() or not path.is_file() or root not in path.resolve().parents:
            skipped.append(clean)
            continue
        size = path.stat().st_size
        path.unlink()
        freed += size
        removed += 1
    return {"removed": removed, "freed_bytes": freed, "skipped": skipped}
