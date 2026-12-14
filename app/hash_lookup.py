"""Find which archived item holds a file, given its SHA256. Reads only what the app already recorded."""

from __future__ import annotations

import json
import re
from pathlib import Path

HEX64 = re.compile(r"^[0-9a-f]{64}$")
MAX_RESULTS = 50


def clean_digest(text: str) -> str:
    value = (text or "").strip().lower()
    if value.startswith("sha256:"):
        value = value[7:]
    if not HEX64.match(value):
        raise ValueError("Enter a SHA256 digest: 64 letters and numbers from 0-9 and a-f.")
    return value


def _owner(rel: str, items: list[dict]) -> dict | None:
    """The item whose folder holds this archive path. The longest folder wins."""
    best = None
    for item in items:
        folder = (item.get("relpath") or "").replace("\\", "/").strip("/")
        if folder and (rel == folder or rel.startswith(folder + "/")) and (best is None or len(folder) > len(best["relpath"])):
            best = item
    return best


def _row(item: dict | None, path: str, source: str) -> dict:
    return {
        "item_id": (item or {}).get("id"),
        "name": (item or {}).get("name") or "",
        "path": path,
        "source": source,
    }


def lookup(digest: str, base_dir: str, items: list[dict], manifest_path: Path | None, hash_cache_path: Path | None, checksum_data: dict | None) -> dict:
    sha = clean_digest(digest)
    found: list[dict] = []
    seen: set[tuple] = set()
    by_id = {item["id"]: item for item in items}

    def add(row: dict) -> None:
        key = (row["item_id"], row["path"])
        if key not in seen and len(found) < MAX_RESULTS:
            seen.add(key)
            found.append(row)

    base = Path(base_dir)
    if hash_cache_path and hash_cache_path.is_file():
        try:
            rows = (json.loads(hash_cache_path.read_text(encoding="utf-8")) or {}).get("files") or {}
        except (OSError, ValueError, AttributeError):
            rows = {}
        for key, value in rows.items() if isinstance(rows, dict) else ():
            if isinstance(value, list) and len(value) == 3 and str(value[2]).lower() == sha:
                try:
                    rel = Path(key).relative_to(base).as_posix()
                except ValueError:
                    continue
                add(_row(_owner(rel, items), rel, "hashed in this archive"))
    if manifest_path and manifest_path.is_file():
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        for entry in data.get("items") or [] if isinstance(data, dict) else []:
            if not isinstance(entry, dict):
                continue
            for row in entry.get("files") or []:
                if isinstance(row, dict) and str(row.get("sha256") or "").lower() == sha:
                    item = by_id.get(str(entry.get("id") or "")) or {"id": entry.get("id"), "name": entry.get("name")}
                    add(_row(item, str(row.get("path") or ""), "archive manifest"))
    for item_id, report in (checksum_data or {}).items():
        files = (report or {}).get("files") if isinstance(report, dict) else None
        for row in files or []:
            if not isinstance(row, dict):
                continue
            if str(row.get("sha256") or "").lower() == sha:
                add(_row(by_id.get(item_id) or {"id": item_id}, str(row.get("path") or ""), "upstream checksum"))
            elif str(row.get("local_sha256") or "").lower() == sha:
                add(_row(by_id.get(item_id) or {"id": item_id}, str(row.get("path") or ""), "checked in this archive"))
    if found:
        names = sorted({row["name"] or row["item_id"] or "an unlisted file" for row in found})
        message = f"Found in {len(names)} item(s): " + ", ".join(names[:5]) + ("." if len(names) <= 5 else f" and {len(names) - 5} more.")
    else:
        message = "No file with that SHA256 is recorded. Export the archive manifest or check the items first, so every file has a digest."
    return {"sha256": sha, "matches": found, "message": message}
