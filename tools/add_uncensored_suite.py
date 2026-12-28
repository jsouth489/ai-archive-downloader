"""Add suite 11 (uncensored and abliterated models) to data/catalog.json.

    python tools/add_uncensored_suite.py [data/catalog.json]

The rows come from tools/uncensored_sources.json, which holds the repo ids, the
files to keep and their byte counts as read from the Hugging Face API. Running it
again replaces suite 11 rather than adding a second copy. Every row it writes
carries the "uncensored" tag, and so does the community abliterated row in suite 1.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.categories import assign_category, assign_taxonomy  # noqa: E402
from tools.refresh_catalog import sort_catalog_items  # noqa: E402

SUITE = 11
DIR = "11-uncensored"
TAG = "uncensored"
SOURCES = ROOT / "tools" / "uncensored_sources.json"
# Rows outside suite 11 that are uncensored builds too.
OTHER_UNCENSORED = {"Qwen4-35B-A3B abliterated Q4_K_M (community)"}

SUITE_ROW = {
    "n": SUITE,
    "short": "Uncensored",
    "title": "Uncensored and abliterated models",
    "intro": (
        "Models with their refusal behaviour removed, either by abliteration (the refusal direction is "
        "projected out of the weights) or by fine-tuning to comply. It holds every public OBLITERATUS model "
        "from Pliny the Liberator, the OBLITERATUS and Heretic tools that make them, and the most used "
        "abliterated builds from huihui-ai, mlabonne, HauhauCS, Dolphin, Nous Hermes and WhiteRabbitNeo. "
        "Every row carries the Uncensored tag, so the Uncensored filter shows or hides them anywhere in the app."
    ),
    "dir": DIR,
    "warning": (
        "These models answer requests the original models refuse. They are third-party builds: read each "
        "model card, scan the files, and keep them beside the official weights rather than instead of them. "
        "Several ship custom Python code that runs when you load them with trust_remote_code."
    ),
}

GIANT_GB = 300


def _pack_key(row: dict) -> str:
    name = row["name"]
    if row.get("kind") == "gh":
        return "Abliteration tools (OBLITERATUS, Heretic and more)"
    if row["gb"] >= GIANT_GB:
        return "solo"
    if name.startswith("OBLITERATUS Qwen4"):
        return "OBLITERATUS Qwen4-35B-A3B"
    if re.match(r"OBLITERATUS Qwen3\.(8|6)-27B", name):
        return "OBLITERATUS Qwen3.8 and Qwen3.6 27B"
    if name.startswith(("OBLITERATUS Moonlight", "OBLITERATUS feyospace")):
        return "OBLITERATUS Moonlight and feyospace"
    if name.startswith("OBLITERATUS"):
        return "OBLITERATUS small models"
    if row["gb"] >= 60:
        return "Uncensored large models"
    if row["gb"] >= 12:
        return "Uncensored mid-size models"
    return "Uncensored small models"


def _leaf(repo: str, name: str) -> str:
    leaf = repo.split("/", 1)[1]
    if "GGUF" in name and not leaf.upper().endswith("GGUF"):
        # A GGUF copy picked out of a mixed repo. Its own folder keeps it apart from
        # the safetensors row and from any separate -GGUF repo of the same model.
        leaf += "-Q4-GGUF"
    return leaf


def build_rows(sources: dict) -> list[dict]:
    rows: list[dict] = []
    for spec in sources["tools"]:
        nbytes = int(spec["kb"]) * 1024
        rows.append({
            "name": spec["name"], "src": spec["repo"], "kind": "gh", "license": spec["license"],
            "bytes": nbytes, "estimated": True, "tier": spec["tier"], "note": spec["note"],
            "include": [], "exclude": [], "method": "git", "leaf": spec["repo"].split("/", 1)[1],
        })
    for spec in sources["models"]:
        rows.append({
            "name": spec["name"], "src": spec["repo"], "kind": "hf", "license": spec["license"],
            "bytes": int(spec["bytes"]), "estimated": False, "tier": spec["tier"], "note": spec["note"],
            "include": list(spec["include"]), "exclude": list(spec["exclude"]), "method": spec["method"],
            "leaf": _leaf(spec["repo"], spec["name"]),
            "gated": bool(spec.get("gated")),
        })
    items = []
    for index, row in enumerate(rows, 1):
        gb = round(row["bytes"] / 1e9, 2) if row["bytes"] >= 1e9 else round(row["bytes"] / 1e9, 4)
        item = {
            "id": f"s{SUITE:02d}-{index:03d}",
            "catalog_key": f"{SUITE}:{row['name']}",
            "suite": SUITE,
            "name": row["name"],
            "src": row["src"],
            "kind": row["kind"],
            "license": row["license"],
            "gb": gb,
            "size_bytes_est": row["bytes"],
            "tier": row["tier"],
            "note": row["note"],
            "include": row["include"],
            "exclude": row["exclude"],
            "leaf": row["leaf"],
            "relpath": f"{DIR}/{row['leaf']}",
            "download_url": None,
            "method": row["method"],
            "started": False,
            "estimated": row["estimated"],
            "gated": bool(row.get("gated")),
            "companion_group": None,
            "bundles_companions": False,
            "packages": [],
            "docker_image": None,
            "helper_command": None,
            "source_command": None,
            "custom": False,
            "tags": [TAG],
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
    for item in data["items"]:
        tags = [tag for tag in item.get("tags") or [] if tag != TAG]
        if item["name"] in OTHER_UNCENSORED:
            tags.append(TAG)
        item["tags"] = tags
    new_items = build_rows(sources)
    data["items"].extend(new_items)
    sort_catalog_items(data)
    data["packs"].extend(build_packs(new_items, len(data["packs"]) + 1))
    data["item_count"] = len(data["items"])
    tree = data.get("folder_tree") or ""
    line = f"  {DIR}\\          uncensored and abliterated weights, OBLITERATUS and Heretic"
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
