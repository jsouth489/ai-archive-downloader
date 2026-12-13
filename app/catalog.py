"""Bundled catalog access, filters, and companion warnings."""

from __future__ import annotations

import json
from pathlib import Path

from app.categories import matches_maker, matches_model, matches_section, matches_uncensored, search_blob
from app.risk import item_risk, pickle_warning
from app.util import license_group

DONE_STATUSES = {"completed", "on_nas"}
ACTIVE_STATUSES = {"queued", "downloading", "verifying", "paused"}


class Catalog:
    def __init__(self, data: dict):
        self.data = data
        self.items = {item["id"]: item for item in data["items"]}
        self.packs = {pack["id"]: pack for pack in data["packs"]}
        self.by_name = {item["name"]: item for item in data["items"]}

    @classmethod
    def load(cls, path: Path) -> Catalog:
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def suite_dir(self, suite: int) -> str:
        for row in self.data["suites"]:
            if int(row["n"]) == int(suite):
                return row["dir"]
        raise KeyError(f"unknown suite {suite}")

    def get(self, item_id: str, custom_items: list[dict] | None = None) -> dict | None:
        if item_id in self.items:
            return self.items[item_id]
        for item in custom_items or []:
            if item["id"] == item_id:
                return item
        return None

    def all_items(self, custom_items: list[dict] | None = None) -> list[dict]:
        return list(self.items.values()) + list(custom_items or [])

    def pack_item_ids(self, pack_id: str, custom_items: list[dict] | None = None) -> list[str]:
        pack = self.packs.get(pack_id)
        ids: list[str] = []
        if pack:
            ids.extend(pack["item_ids"])
        for item in custom_items or []:
            if item.get("pack_id") == pack_id:
                ids.append(item["id"])
        return ids


def item_status(item: dict, record: dict | None) -> str:
    if item.get("method") == "manual":
        return "manual"
    if record and record.get("status"):
        return record["status"]
    if item.get("started"):
        return "started"
    return "not_started"


def filter_items(
    items: list[dict],
    records: dict,
    *,
    suite: str | None = None,
    tier: str | None = None,
    status: str | None = None,
    license_name: str | None = None,
    category: str | None = None,
    maker: str | None = None,
    model: str | None = None,
    section: str | None = None,
    q: str | None = None,
    uncensored: str | None = None,
    tag: str | None = None,
) -> list[dict]:
    from app.item_meta import has_tag, record_blob

    query = (q or "").strip().lower()
    selected = []
    for item in items:
        if category and category not in {"all", ""}:
            if category == "custom":
                if not item.get("custom"):
                    continue
            elif item.get("category") != category:
                continue
        if not matches_maker(item, maker or ""):
            continue
        if not matches_model(item, model or ""):
            continue
        if not matches_section(item, section or ""):
            continue
        if not matches_uncensored(item, uncensored or ""):
            continue
        if suite and suite not in {"all", ""} and str(item["suite"]) != str(suite):
            continue
        if tier and tier not in {"all", ""} and item["tier"] != tier:
            continue
        group = license_group(item.get("license") or "")
        if license_name and license_name not in {"all", ""} and group != license_name and item.get("license") != license_name:
            continue
        current = item_status(item, records.get(item["id"]))
        if status and status not in {"all", ""} and current != status:
            continue
        if query and query not in search_blob(item) and query not in record_blob(records.get(item["id"])):
            continue
        if tag and tag not in {"all", ""} and not has_tag(item, records.get(item["id"]), tag):
            continue
        selected.append(item)
    return selected


def companion_ids(catalog: Catalog, item: dict, custom_items: list[dict]) -> list[str]:
    group = item.get("companion_group")
    if not group:
        return []
    ids = []
    for candidate in catalog.all_items(custom_items):
        if candidate.get("companion_group") == group:
            ids.append(candidate["id"])
    return ids


def queue_warnings(catalog: Catalog, custom_items: list[dict], item_ids: list[str], records: dict) -> list[str]:
    warnings = []
    selected = []
    for item_id in item_ids:
        item = catalog.get(item_id, custom_items)
        if item:
            selected.append(item)
    if any(item["suite"] == 3 for item in selected):
        text = catalog.data.get("warnings", {}).get("3")
        if text:
            warnings.append("Suite 3 GGUF trap: " + text)
    plain = [item["name"] for item in selected if str(item.get("download_url") or item.get("src") or "").startswith("http://")]
    if plain:
        warnings.append(
            "Plain http download, so nothing protects it in transit and no checksum may be available: " + ", ".join(plain[:5])
        )
    risky = [item["name"] for item in selected if item_risk(item, records.get(item["id"]))["pickle"]]
    if risky:
        warnings.append(pickle_warning(risky))
    seen_groups = set()
    id_set = set(item_ids)
    doneish = set()
    for item in catalog.all_items(custom_items):
        status = item_status(item, records.get(item["id"]))
        if status in DONE_STATUSES or status in ACTIVE_STATUSES or item["id"] in id_set:
            doneish.add(item["id"])
    for item in selected:
        group = item.get("companion_group")
        if not group or group in seen_groups:
            continue
        seen_groups.add(group)
        missing = []
        for sibling_id in companion_ids(catalog, item, custom_items):
            if sibling_id not in doneish:
                sibling = catalog.get(sibling_id, custom_items)
                missing.append(sibling["name"] if sibling else sibling_id)
        if missing:
            warnings.append(
                f"Companion files for {group} are not queued yet: " + ", ".join(missing) + "."
            )
    return warnings
