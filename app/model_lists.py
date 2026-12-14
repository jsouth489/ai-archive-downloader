"""Favorites and named lists of catalog rows.

Kept in the app's data folder, and copied into the archive folder as _collections.json, so a
new computer or a restore from the archive alone brings them back. The newer of the two copies
wins, and a damaged local file falls back to the archive copy. A row id that later leaves the
catalog stays in the file and is shown as missing, so nothing a person picked is dropped
without a word.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

FILE_NAME = "collections.json"
ARCHIVE_NAME = "_collections.json"
EXPORT_FORMAT = "offline-ai-archive-list"
EXPORT_VERSION = 1
MAX_LISTS = 100
MAX_ITEMS = 2000
MAX_FAVORITES = 5000
MAX_NAME = 80
_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,120}$")


class CollectionError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def clean_name(value) -> str:
    if not isinstance(value, str):
        raise CollectionError("A list name is plain text.")
    name = " ".join(value.split())
    if not name:
        raise CollectionError("Give the list a name.")
    if len(name) > MAX_NAME:
        raise CollectionError(f"Keep the list name to {MAX_NAME} characters or fewer.")
    if any(ord(ch) < 32 for ch in name):
        raise CollectionError("The list name has a control character in it.")
    return name


def clean_ids(values, limit: int = MAX_ITEMS) -> list[str]:
    if values is None:
        return []
    if not isinstance(values, list):
        raise CollectionError("Row ids come as a list.")
    out: list[str] = []
    for value in values:
        if not isinstance(value, str) or not _ID_PATTERN.match(value):
            raise CollectionError("A row id has characters that no catalog row uses.")
        if value not in out:
            out.append(value)
    if len(out) > limit:
        raise CollectionError(f"Use {limit} rows or fewer.")
    return out


def _slug(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "list"
    slug, n = base, 2
    while slug in taken:
        slug = f"{base}-{n}"
        n += 1
    return slug


class Collections:
    def __init__(self, data_dir: Path, clock=time.time, base_dir: str | None = None, mirror: bool = False):
        self.path = Path(data_dir) / FILE_NAME
        self.clock = clock
        self.base_dir = base_dir
        # The archive copy is read and written only once the user has chosen a folder.
        self.mirror = bool(mirror and base_dir)
        self.warning: str | None = None
        self._lock = threading.RLock()
        self._data = self._load()

    # Storage

    def archive_path(self) -> Path | None:
        if not self.mirror or not self.base_dir:
            return None
        from app.paths import join_path

        return Path(join_path(self.base_dir, ARCHIVE_NAME))

    def set_base(self, base_dir: str) -> None:
        with self._lock:
            self.base_dir = base_dir
            self.mirror = True
            self._data = self._load()

    @staticmethod
    def _read(path: Path | None) -> tuple[dict | None, bool]:
        """The file's content, and whether it was there but damaged."""
        if path is None:
            return None, False
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None, False
        except (OSError, ValueError):
            return None, True
        return (raw, False) if isinstance(raw, dict) else (None, True)

    def _load(self) -> dict:
        local, damaged = self._read(self.path)
        if damaged:
            # A damaged file is kept beside the new one rather than overwritten.
            try:
                os.replace(self.path, self.path.with_suffix(".damaged.json"))
            except OSError:
                pass
        remote, _remote_damaged = self._read(self.archive_path())
        self.warning = None
        chosen = local
        if remote is not None and (local is None or str(remote.get("updated_at") or "") > str(local.get("updated_at") or "")):
            chosen = remote
            if damaged:
                self.warning = "The favorites and lists file on this computer was damaged, so they were read from the copy in the archive."
        elif damaged:
            self.warning = "The favorites and lists file on this computer was damaged and set aside, and the archive has no copy."
        if chosen is None:
            return {"favorites": [], "lists": [], "updated_at": ""}
        return self._clean(chosen)

    @staticmethod
    def _clean(raw: dict) -> dict:
        favorites = [i for i in raw.get("favorites") or [] if isinstance(i, str) and _ID_PATTERN.match(i)]
        lists = []
        for entry in raw.get("lists") or []:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not isinstance(entry.get("name"), str):
                continue
            items = [i for i in entry.get("items") or [] if isinstance(i, str) and _ID_PATTERN.match(i)]
            lists.append({"id": entry["id"], "name": entry["name"][:MAX_NAME], "items": items[:MAX_ITEMS],
                          "created": entry.get("created"), "updated": entry.get("updated")})
        return {"favorites": favorites[:MAX_FAVORITES], "lists": lists[:MAX_LISTS], "updated_at": str(raw.get("updated_at") or "")}

    @staticmethod
    def _write(path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(temp, path)

    def _save(self) -> None:
        now = float(self.clock())
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + f".{int((now % 1) * 1_000_000):06d}Z"
        self._data["updated_at"] = stamp
        self._write(self.path, self._data)
        target = self.archive_path()
        if target is None:
            return
        try:
            self._write(target, self._data)
            self.warning = None
        except OSError as exc:
            self.warning = f"Could not copy favorites and lists into the archive: {exc}"

    # Favorites

    def favorites(self) -> list[str]:
        with self._lock:
            return list(self._data["favorites"])

    def set_favorite(self, item_id: str, on: bool) -> list[str]:
        clean_ids([item_id])
        with self._lock:
            favs = self._data["favorites"]
            if on and item_id not in favs:
                if len(favs) >= MAX_FAVORITES:
                    raise CollectionError(f"You can star up to {MAX_FAVORITES} rows.")
                favs.append(item_id)
            elif not on and item_id in favs:
                favs.remove(item_id)
            else:
                return list(favs)
            self._save()
            return list(favs)

    # Lists

    def lists(self) -> list[dict]:
        with self._lock:
            return [dict(entry, items=list(entry["items"])) for entry in self._data["lists"]]

    def get(self, list_id: str) -> dict:
        with self._lock:
            for entry in self._data["lists"]:
                if entry["id"] == list_id:
                    return dict(entry, items=list(entry["items"]))
        raise CollectionError("That list no longer exists.", 404)

    def _find(self, list_id: str) -> dict:
        for entry in self._data["lists"]:
            if entry["id"] == list_id:
                return entry
        raise CollectionError("That list no longer exists.", 404)

    def create(self, name, item_ids=None) -> dict:
        name = clean_name(name)
        ids = clean_ids(item_ids)
        with self._lock:
            if len(self._data["lists"]) >= MAX_LISTS:
                raise CollectionError(f"You can keep up to {MAX_LISTS} lists.")
            if any(entry["name"].lower() == name.lower() for entry in self._data["lists"]):
                raise CollectionError("A list with that name already exists.", 409)
            now = self.clock()
            entry = {"id": _slug(name, {e["id"] for e in self._data["lists"]}), "name": name, "items": ids, "created": now, "updated": now}
            self._data["lists"].append(entry)
            self._save()
            return dict(entry, items=list(ids))

    def rename(self, list_id: str, name) -> dict:
        name = clean_name(name)
        with self._lock:
            entry = self._find(list_id)
            if any(e is not entry and e["name"].lower() == name.lower() for e in self._data["lists"]):
                raise CollectionError("A list with that name already exists.", 409)
            entry["name"] = name
            entry["updated"] = self.clock()
            self._save()
            return dict(entry, items=list(entry["items"]))

    def delete(self, list_id: str) -> None:
        with self._lock:
            entry = self._find(list_id)
            self._data["lists"].remove(entry)
            self._save()

    def change_items(self, list_id: str, add=None, remove=None) -> dict:
        add_ids = clean_ids(add)
        remove_ids = set(clean_ids(remove))
        with self._lock:
            entry = self._find(list_id)
            items = [i for i in entry["items"] if i not in remove_ids]
            for item_id in add_ids:
                if item_id not in items:
                    items.append(item_id)
            if len(items) > MAX_ITEMS:
                raise CollectionError(f"A list holds up to {MAX_ITEMS} rows.")
            entry["items"] = items
            entry["updated"] = self.clock()
            self._save()
            return dict(entry, items=list(items))

    def lists_for(self, item_id: str) -> list[str]:
        with self._lock:
            return [entry["id"] for entry in self._data["lists"] if item_id in entry["items"]]

    def membership(self) -> dict[str, list[str]]:
        with self._lock:
            out: dict[str, list[str]] = {}
            for entry in self._data["lists"]:
                for item_id in entry["items"]:
                    out.setdefault(item_id, []).append(entry["id"])
            return out


def export_list(entry: dict, by_id: dict[str, dict]) -> dict:
    rows = []
    for item_id in entry["items"]:
        item = by_id.get(item_id) or {}
        rows.append({"id": item_id, "catalog_key": item.get("catalog_key"), "name": item.get("name"), "src": item.get("src")})
    return {"format": EXPORT_FORMAT, "version": EXPORT_VERSION, "name": entry["name"], "items": rows}


def match_import(payload: dict, items: list[dict]) -> tuple[str, list[str], list[str]]:
    """Map an exported list onto this catalog by row id, then catalog key, then source.

    Returns the list name, the ids found and the names of rows that are not in this catalog.
    """
    if not isinstance(payload, dict) or payload.get("format") != EXPORT_FORMAT:
        raise CollectionError("That file is not an exported list from this app.")
    if int(payload.get("version") or 0) > EXPORT_VERSION:
        raise CollectionError("That list was exported by a newer version of the app.")
    name = clean_name(payload.get("name"))
    rows = payload.get("items")
    if not isinstance(rows, list) or len(rows) > MAX_ITEMS:
        raise CollectionError(f"An exported list holds up to {MAX_ITEMS} rows.")
    by_id = {item["id"]: item for item in items}
    by_key = {item.get("catalog_key"): item for item in items if item.get("catalog_key")}
    by_src = {str(item.get("src") or "").lower(): item for item in items if item.get("src")}
    found: list[str] = []
    missing: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        hit = by_id.get(row.get("id")) or by_key.get(row.get("catalog_key")) or by_src.get(str(row.get("src") or "").lower())
        if hit:
            if hit["id"] not in found:
                found.append(hit["id"])
        else:
            missing.append(str(row.get("name") or row.get("id") or "unnamed row")[:120])
    return name, found, missing
