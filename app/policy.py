"""Policy rules checked before items are queued.

A team with a model approval process can block items by license type, by pickle risk,
by gated access or by size. Listed item ids are always allowed. The rules are stored in
the "policy" setting and can be written into the archive manifest, so a copy of the
archive records which rules it was built under.
"""

from __future__ import annotations

from app.risk import item_risk

LICENSE_KINDS = ("open", "restricted", "custom", "unknown")
LICENSE_WORDS = {
    "open": "an open license",
    "restricted": "a non-commercial or research-only license",
    "custom": "custom license terms",
    "unknown": "an unknown license",
}
DEFAULT_POLICY = {
    "block_license_kinds": [],
    "block_pickle": False,
    "block_unsafe_pickle": False,
    "block_gated": False,
    "max_item_gb": None,
    "allow_ids": [],
    "note": "",
}
MAX_NOTE = 2000
MAX_ALLOW = 1000


def validate_policy(payload: dict | None) -> dict:
    """Return a clean policy, or raise ValueError with a plain message."""
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise ValueError("The policy must be an object.")
    unknown = sorted(set(payload) - set(DEFAULT_POLICY))
    if unknown:
        raise ValueError("Unknown policy rule: " + ", ".join(unknown) + ".")
    kinds = payload.get("block_license_kinds", [])
    if not isinstance(kinds, list) or any(kind not in LICENSE_KINDS for kind in kinds):
        raise ValueError("License types to block must be from: open, restricted, custom, unknown.")
    for key in ("block_pickle", "block_unsafe_pickle", "block_gated"):
        if not isinstance(payload.get(key, False), bool):
            raise ValueError(f"{key} must be true or false.")
    limit = payload.get("max_item_gb")
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int | float) or not 0 < float(limit) <= 1_000_000:
            raise ValueError("The size limit must be a number of GB above 0, or empty for no limit.")
        limit = float(limit)
    allow = payload.get("allow_ids", [])
    if not isinstance(allow, list) or any(not isinstance(item_id, str) or not item_id.strip() for item_id in allow):
        raise ValueError("Allowed item ids must be a list of ids.")
    if len(allow) > MAX_ALLOW:
        raise ValueError(f"List at most {MAX_ALLOW} allowed item ids.")
    note = payload.get("note", "")
    if not isinstance(note, str) or len(note) > MAX_NOTE:
        raise ValueError(f"The note must be text under {MAX_NOTE} characters.")
    return {
        "block_license_kinds": [kind for kind in LICENSE_KINDS if kind in kinds],
        "block_pickle": bool(payload.get("block_pickle", False)),
        "block_unsafe_pickle": bool(payload.get("block_unsafe_pickle", False)),
        "block_gated": bool(payload.get("block_gated", False)),
        "max_item_gb": limit,
        "allow_ids": sorted({item_id.strip() for item_id in allow}),
        "note": note.strip(),
    }


def get_policy(settings: dict | None) -> dict:
    """The policy from settings, falling back to no rules when it is missing or damaged."""
    raw = (settings or {}).get("policy")
    try:
        return validate_policy(raw if isinstance(raw, dict) else {})
    except ValueError:
        return validate_policy({})


def is_active(policy: dict) -> bool:
    return bool(
        policy.get("block_license_kinds")
        or policy.get("block_pickle")
        or policy.get("block_unsafe_pickle")
        or policy.get("block_gated")
        or policy.get("max_item_gb")
    )


def _gb(item: dict) -> float:
    try:
        if item.get("gb") is not None:
            return float(item["gb"])
        return int(item.get("size_bytes_est") or 0) / 1e9
    except (TypeError, ValueError):
        return 0.0


def evaluate(item: dict, record: dict | None, policy: dict) -> list[str]:
    """Plain reasons this item breaks the policy. An empty list means it may be queued."""
    if item.get("id") in set(policy.get("allow_ids") or []):
        return []
    record = record or {}
    risk = item_risk(item, record)
    reasons = []
    kind = risk["license_kind"]
    if kind in (policy.get("block_license_kinds") or []):
        reasons.append(f"Its license ({item.get('license') or 'not stated'}) is {LICENSE_WORDS[kind]}, which the policy blocks.")
    if policy.get("block_pickle") and risk["pickle"] is not False and record.get("pickle_scan") != "clean":
        if risk["pickle"]:
            reasons.append("It has pickle-format files, which can run code when loaded, and they have not passed a pickle scan.")
        else:
            reasons.append("It may hold pickle-format files, which can run code when loaded, and no pickle scan has cleared it.")
    if policy.get("block_gated") and item.get("gated"):
        reasons.append("It is a gated repo, which the policy blocks.")
    limit = policy.get("max_item_gb")
    size = _gb(item)
    if limit and size > float(limit):
        reasons.append(f"It is about {size:,.1f} GB, over the policy limit of {float(limit):,.1f} GB.")
    return reasons


def check_queue(items: list[dict], records: dict, policy: dict) -> dict:
    allowed = []
    blocked = []
    for item in items:
        reasons = evaluate(item, (records or {}).get(item["id"]), policy)
        if reasons:
            blocked.append({"id": item["id"], "name": item.get("name") or item["id"], "reasons": reasons})
        else:
            allowed.append(item["id"])
    return {"allowed": allowed, "blocked": blocked, "policy_active": is_active(policy), "summary": describe(policy)}


def describe(policy: dict) -> str:
    if not is_active(policy):
        return "No policy rules are set, so any item can be queued."
    parts = []
    kinds = policy.get("block_license_kinds") or []
    if kinds:
        parts.append("blocks " + ", ".join(LICENSE_WORDS[kind] for kind in kinds))
    if policy.get("block_pickle"):
        parts.append("blocks pickle-format files unless a pickle scan cleared them")
    elif policy.get("block_unsafe_pickle"):
        parts.append("stops a download whose pickle scan finds code that runs on load")
    if policy.get("block_gated"):
        parts.append("blocks gated repos")
    if policy.get("max_item_gb"):
        parts.append(f"blocks items over {float(policy['max_item_gb']):,.1f} GB")
    text = "The policy " + "; ".join(parts) + "."
    allow = policy.get("allow_ids") or []
    if allow:
        text += f" {len(allow)} item(s) are always allowed."
    return text


def policy_manifest_entry(policy: dict) -> dict:
    """The rules to embed in ARCHIVE-MANIFEST.json."""
    clean = validate_policy(policy)
    return {"format": "offline-ai-archive-policy-v1", "active": is_active(clean), "summary": describe(clean), "rules": clean}
