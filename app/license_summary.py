"""Aggregate SPDX and catalog licenses across archived models into Markdown and JSON.

This reads catalog license labels only. It is not legal advice.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime

from app.aibom import SPDX_IDS
from app.manifest import _tracked
from app.planner import is_model
from app.risk import license_kind

NOTE = "This summary reads each item's catalog license label only. It is not legal advice. Read each license before you rely on it."


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def spdx_id(text: str) -> str:
    raw = (text or "").strip()
    if not raw or raw.lower() in {"unknown", "n/a"}:
        return ""
    mapped = SPDX_IDS.get(raw.lower())
    if mapped:
        return mapped
    if raw.lower().startswith("apache"):
        return "Apache-2.0"
    return ""


def license_summary(items: list[dict], records: dict, scope: str = "archive") -> dict:
    records = records or {}
    rows = []
    for item in items:
        record = records.get(item["id"]) or {}
        if scope == "archive" and not _tracked(item, record):
            continue
        license_text = item.get("license") or "Unknown"
        rows.append({
            "id": item["id"],
            "name": item.get("name") or item["id"],
            "license": license_text,
            "spdx": spdx_id(license_text),
            "license_kind": license_kind(license_text),
            "model": is_model(item),
            "gated": bool(item.get("gated")),
        })
    grouped: dict[str, dict] = {}
    for row in rows:
        key = row["spdx"] or row["license"] or "Unknown"
        bucket = grouped.setdefault(key, {
            "license": row["license"],
            "spdx": row["spdx"],
            "license_kind": row["license_kind"],
            "count": 0,
            "model_count": 0,
            "item_ids": [],
        })
        bucket["count"] += 1
        if row["model"]:
            bucket["model_count"] += 1
        bucket["item_ids"].append(row["id"])
    licenses = sorted(grouped.values(), key=lambda row: (-row["count"], row["spdx"] or row["license"]))
    kinds = Counter(row["license_kind"] for row in rows)
    return {
        "generated_at": _now(),
        "scope": scope,
        "item_count": len(rows),
        "model_count": sum(1 for row in rows if row["model"]),
        "gated_count": sum(1 for row in rows if row["gated"]),
        "by_kind": {kind: int(kinds.get(kind, 0)) for kind in ("open", "restricted", "custom", "unknown")},
        "licenses": licenses,
        "items": rows,
        "note": NOTE,
    }


def to_json(summary: dict) -> str:
    return json.dumps(summary, indent=2, ensure_ascii=False) + "\n"


def to_markdown(summary: dict) -> str:
    lines = [
        "# License summary",
        "",
        f"Generated {summary.get('generated_at') or _now()}.",
        f"Scope: {summary.get('scope') or 'archive'}.",
        "",
        f"- Items: {summary.get('item_count') or 0}",
        f"- Models: {summary.get('model_count') or 0}",
        f"- Gated items: {summary.get('gated_count') or 0}",
        "",
        "## Counts by license kind",
        "",
    ]
    for kind, count in (summary.get("by_kind") or {}).items():
        lines.append(f"- {kind}: {count}")
    lines += ["", "## Licenses", "", "| SPDX | Catalog label | Kind | Items | Models |", "| --- | --- | --- | --- | --- |"]
    for row in summary.get("licenses") or []:
        spdx = row.get("spdx") or ""
        label = str(row.get("license") or "Unknown").replace("|", "/")
        lines.append(f"| {spdx or '(none)'} | {label} | {row.get('license_kind') or ''} | {row.get('count') or 0} | {row.get('model_count') or 0} |")
    lines += ["", NOTE, ""]
    return "\n".join(lines)
