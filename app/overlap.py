"""Find rows that would store the same weights twice, across built-in and custom rows.

Computed on read, never saved into catalog.json. Nothing here blocks the queue.

Kinds
    duplicate  the same method, repo and file patterns (what find_duplicate already rejects)
    overlap    the same files would land twice: one row's snapshot already holds the other
               row's files, or two rows hold the same quantization of the same model
    related    the same model in another format, such as safetensors beside a Q4 GGUF.
               Often on purpose; shown so the choice is visible, not as a warning.
"""

from __future__ import annotations

import re
from fnmatch import fnmatch

from app.categories import is_uncensored
from app.hardware import describe
from app.planner import item_gb, variant_key

REPO_METHODS = frozenset({"hf_snapshot", "hf_files", "git", "http", "modelscope", "ollama"})
SIZE_TOLERANCE = 0.15


_LAYOUT_WORDS = re.compile(r"\b(split|gguf|sharded|single file)\b")


def model_key(item: dict) -> str | None:
    """variant_key without words that only describe the file layout."""
    key = variant_key(item)
    if not key:
        return None
    family, _, name = key.partition("|")
    name = " ".join(_LAYOUT_WORDS.sub(" ", name).split())
    return f"{family}|{name}" if name else None


def file_format(item: dict) -> str:
    text = " ".join([str(item.get("name") or ""), str(item.get("src") or "")] + [str(part) for part in item.get("include") or []]).lower()
    return "gguf" if "gguf" in text else "weights"


def pair_key(a: str, b: str) -> str:
    return "|".join(sorted((str(a), str(b))))


def _source(item: dict) -> str:
    method = item.get("method") or ""
    if method not in REPO_METHODS:
        return ""
    if method == "http":
        value = str(item.get("download_url") or item.get("src") or "")
    else:
        value = str(item.get("src") or "")
    value = value.strip().lower().rstrip("/")
    if value.endswith(".git"):
        value = value[:-4]
    if not value:
        return ""
    family = "hf" if method.startswith("hf") else method
    prefix = {"dataset": "datasets/", "space": "spaces/"}.get(item.get("repo_type"), "")
    return f"{family}:{prefix}{value}"


def _covers(whole: dict, part: dict) -> bool:
    """True when whole downloads everything in the repo that part downloads."""
    if whole.get("include"):
        return False
    wanted = part.get("include") or []
    if not wanted:
        return True
    skipped = whole.get("exclude") or []
    return not any(any(fnmatch(pattern, rule) or fnmatch(pattern.split("/")[-1], rule) for rule in skipped) for pattern in wanted)


def _shared_patterns(a: list[str], b: list[str]) -> bool:
    return any(x == y or fnmatch(x, y) or fnmatch(y, x) for x in a for y in b)


def _close(a: dict, b: dict) -> bool:
    ga, gb = item_gb(a), item_gb(b)
    if not ga or not gb:
        return False
    return abs(ga - gb) / max(ga, gb) <= SIZE_TOLERANCE


def _link(a: dict, b: dict, hw: dict) -> tuple[str, str] | None:
    """(kind, reason) when two rows store something in common, or None."""
    same_source = _source(a) and _source(a) == _source(b)
    qa, qb = (hw.get(a["id"]) or {}).get("quant", ""), (hw.get(b["id"]) or {}).get("quant", "")
    if same_source:
        ia, ib = sorted(a.get("include") or []), sorted(b.get("include") or [])
        if a.get("method") == b.get("method") and ia == ib:
            return "duplicate", "Same repo and the same files."
        if _covers(a, b) or _covers(b, a):
            return "overlap", "Same repo: the full download already holds the other row's files."
        if ia and ib and _shared_patterns(ia, ib):
            return "overlap", "Same repo and matching file patterns."
        if qa and qa == qb and _close(a, b):
            return "overlap", f"Same repo and the same quantization ({qa}) in another file layout."
    if is_uncensored(a) != is_uncensored(b):
        return None  # an abliterated build is different weights, not a copy
    ka, kb = model_key(a), model_key(b)
    if not ka or ka != kb:
        return None
    fa, fb = file_format(a), file_format(b)
    la, lb = _label(qa, fa), _label(qb, fb)
    if fa != fb or qa != qb:
        return "related", f"Same model in a different format ({la} and {lb})."
    if same_source:
        return None  # same repo, different files of the same format: a split download, not a copy
    if _close(a, b):
        return "overlap", f"Same model and the same format ({la}) from another repo."
    return None


def _label(quant: str, fmt: str) -> str:
    if quant:
        return quant
    return "GGUF" if fmt == "gguf" else "full weights"


def find_groups(items: list[dict], records: dict | None = None, dismissed: list[str] | None = None) -> list[dict]:
    records = records or {}
    skip = set(dismissed or [])
    rows = [item for item in items if item.get("id") and (_source(item) or model_key(item))]
    hw = {item["id"]: describe(item, records.get(item["id"])) for item in rows}
    by_source: dict[str, list[dict]] = {}
    by_variant: dict[str, list[dict]] = {}
    for item in rows:
        if _source(item):
            by_source.setdefault(_source(item), []).append(item)
        key = model_key(item)
        if key:
            by_variant.setdefault(key, []).append(item)
    links: dict[str, tuple[str, str, dict, dict]] = {}
    for bucket in list(by_source.values()) + list(by_variant.values()):
        for index, a in enumerate(bucket):
            for b in bucket[index + 1:]:
                key = pair_key(a["id"], b["id"])
                if key in links or key in skip:
                    continue
                found = _link(a, b, hw)
                if found:
                    links[key] = (found[0], found[1], a, b)
    groups = []
    for key, (kind, reason, a, b) in sorted(links.items(), key=lambda entry: ({"duplicate": 0, "overlap": 1, "related": 2}[entry[1][0]], entry[0])):
        smaller = min(item_gb(a), item_gb(b))
        groups.append({
            "pair": key,
            "kind": kind,
            "reason": reason,
            "items": [_brief(a), _brief(b)],
            "extra_gb": round(smaller, 2) if kind != "related" else 0,
        })
    return groups


def _brief(item: dict) -> dict:
    return {
        "id": item["id"],
        "name": item.get("name") or item["id"],
        "src": item.get("src") or "",
        "gb": round(item_gb(item), 2),
        "custom": bool(item.get("custom")),
    }
