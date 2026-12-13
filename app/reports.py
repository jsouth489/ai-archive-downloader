"""A license report for everything in the archive, as CSV."""

from __future__ import annotations

import csv
import io

from app.catalog import item_status
from app.manifest import _tracked
from app.risk import item_risk

COLUMNS = ["id", "name", "status", "license", "license_kind", "gated", "pickle_files", "source", "page_url", "relpath"]

# Spreadsheet apps run a cell that starts with one of these as a formula.
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _cell(value) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_START) else text


def _page_url(item: dict) -> str:
    if item.get("page_url"):
        return item["page_url"]
    src = item.get("src") or ""
    if src.startswith("https://"):
        return src
    if item.get("kind") == "hf" and "/" in src:
        return f"https://huggingface.co/{src}"
    return ""


def license_rows(items: list[dict], records: dict, scope: str = "archive") -> list[dict]:
    """scope "archive" keeps items the archive tracks; "all" keeps the whole catalog."""
    rows = []
    for item in items:
        record = records.get(item["id"]) or {}
        if scope == "archive" and not _tracked(item, record):
            continue
        risk = item_risk(item, record)
        rows.append(
            {
                "id": item["id"],
                "name": item.get("name") or item["id"],
                "status": item_status(item, record),
                "license": item.get("license") or "Unknown",
                "license_kind": risk["license_kind"],
                "gated": "yes" if risk["gated"] else "no",
                "pickle_files": {True: "yes", False: "no", None: "unknown"}[risk["pickle"]],
                "source": item.get("src") or item.get("download_url") or "",
                "page_url": _page_url(item),
                "relpath": item.get("relpath") or "",
            }
        )
    return rows


def to_csv(rows: list[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(COLUMNS)
    for row in rows:
        writer.writerow([_cell(row.get(column)) for column in COLUMNS])
    return buffer.getvalue()
