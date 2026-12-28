"""Add suite 12 (cyber security models) to data/catalog.json.

    python tools/add_cyber_suite.py [data/catalog.json]

The rows come from tools/cyber_sources.json, which holds the repo ids, the files to
keep and their byte counts as read from the Hugging Face file listing, with each
license checked on the repo page. Running it again replaces suite 12 rather than
adding a second copy. Every row it writes carries the "cyber-security" tag, rows
built on an uncensored base also carry "uncensored", and the security rows already
in other suites get the "cyber-security" tag too.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.categories import assign_category, assign_taxonomy  # noqa: E402
from tools.refresh_catalog import sort_catalog_items  # noqa: E402

SUITE = 12
DIR = "12-cyber-security"
TAG = "cyber-security"
UNCENSORED = "uncensored"
SOURCES = ROOT / "tools" / "cyber_sources.json"
GIANT_GB = 300

SUITE_ROW = {
    "n": SUITE,
    "short": "Cyber security",
    "title": "Cyber security models",
    "intro": (
        "Models trained for security work: pentesting, bug hunting, threat analysis, OSINT and secure code "
        "review. Each license was checked on its repo page before the row was added, and GGUF repos pull one "
        "Q4_K_M or similar quant. Every row carries the Cyber security tag, and so do the security models in the "
        "coding and uncensored suites, so the Collection filter can show them all together."
    ),
    "dir": DIR,
    "warning": (
        "Several of these models will help with offensive security tasks, and some are built on uncensored bases. "
        "Use them only on systems you are allowed to test, read each model card for its use terms, and scan "
        "the files before you load them."
    ),
}


def _pack_key(item: dict) -> str:
    if item["kind"] == "gh":
        return "Cyber security tools"
    if item["gb"] >= GIANT_GB:
        return "solo"
    if item["gb"] >= 40:
        return "Cyber security large models"
    if item["gb"] >= 12:
        return "Cyber security mid-size models"
    return "Cyber security small models"


def build_rows(sources: dict) -> list[dict]:
    items = []
    for index, spec in enumerate(sources["models"], 1):
        nbytes = int(spec["bytes"])
        tags = [TAG] + ([UNCENSORED] if spec.get("uncensored") else [])
        leaf = spec.get("leaf") or spec["repo"].split("/", 1)[1]
        kind = spec.get("kind") or "hf"
        item = {
            "id": f"s{SUITE:02d}-{index:03d}",
            "catalog_key": f"{SUITE}:{spec['name']}",
            "suite": SUITE,
            "name": spec["name"],
            "src": spec["repo"],
            "kind": kind,
            "license": spec["license"],
            "gb": round(nbytes / 1e9, 2),
            "size_bytes_est": nbytes,
            "tier": spec["tier"],
            "note": spec["note"],
            "include": list(spec["include"]),
            "exclude": list(spec["exclude"]),
            "leaf": leaf,
            "relpath": f"{DIR}/{leaf}",
            "download_url": None,
            "method": spec["method"],
            "started": False,
            "estimated": bool(spec.get("estimated")),
            "gated": bool(spec.get("gated")),
            "companion_group": None,
            "bundles_companions": False,
            "packages": [],
            "docker_image": None,
            "helper_command": None,
            "source_command": None,
            "custom": False,
            "tags": tags,
        }
        item["category"] = assign_category(item)
        item.update(assign_taxonomy(item))
        items.append(item)
    return items


def build_packs(items: list[dict], first_number: int) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    order: list[str] = []
    for item in items:
        key = _pack_key(item)
        if key == "solo":
            key = item["name"]
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(item)
    packs = []
    for offset, key in enumerate(order):
        members = groups[key]
        number = first_number + offset
        packs.append({
            "id": f"p{number:02d}",
            "number": number,
            "title": key,
            "suite": SUITE,
            "giant": len(members) == 1 and members[0]["gb"] >= GIANT_GB,
            "custom": False,
            "item_ids": [item["id"] for item in members],
            "gb": round(sum(item["gb"] for item in members), 4),
        })
    return packs


def apply(data: dict, sources: dict) -> dict:
    data["items"] = [item for item in data["items"] if item["suite"] != SUITE]
    data["packs"] = [pack for pack in data["packs"] if pack["suite"] != SUITE]
    data["suites"] = [row for row in data["suites"] if int(row["n"]) != SUITE] + [SUITE_ROW]
    if DIR not in data["dirs"]:
        data["dirs"].append(DIR)
    data.setdefault("warnings", {})[str(SUITE)] = SUITE_ROW["warning"]
    existing = set(sources.get("tag_existing") or [])
    for item in data["items"]:
        tags = [tag for tag in item.get("tags") or [] if tag != TAG]
        if item["id"] in existing:
            tags.append(TAG)
        item["tags"] = tags
    new_items = build_rows(sources)
    data["items"].extend(new_items)
    sort_catalog_items(data)
    data["packs"].extend(build_packs(new_items, len(data["packs"]) + 1))
    data["item_count"] = len(data["items"])
    tree = data.get("folder_tree") or ""
    line = f"  {DIR}\\      security, pentest and threat analysis models"
    if DIR not in tree:
        marker = "  SHA256SUMS-INDEX.txt"
        data["folder_tree"] = tree.replace(marker, line + "\n" + marker) if marker in tree else tree + "\n" + line
    return data


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else ROOT / "data" / "catalog.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    sources = json.loads(SOURCES.read_text(encoding="utf-8"))
    apply(data, sources)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    added = [item for item in data["items"] if item["suite"] == SUITE]
    print(f"suite {SUITE}: {len(added)} rows, {round(sum(i['gb'] for i in added) / 1000, 2)} TB; catalog now {data['item_count']} items")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
