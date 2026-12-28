"""Refresh data/catalog.json from the supported upstream sources.

    python tools/refresh_catalog.py                  # check, print a report, do not write
    python tools/refresh_catalog.py --write          # write the catalog when updates are found
    python tools/refresh_catalog.py --validate-only  # schema and metadata only

The weekly catalog-refresh workflow runs this, then opens a pull request when the
catalog changed. It never pushes to main. Fetch is injectable so tests can mock
Hugging Face and GitHub without the network.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import UTC, datetime
from fnmatch import fnmatch
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.catalog_feed import catalog_problem, version_key  # noqa: E402
from app.catalog_updater import GH_REPOS, HF_AUTHORS  # noqa: E402
from app.categories import SECTIONS  # noqa: E402
from app.mirror import safe_relative  # noqa: E402

CATALOG_PATH = ROOT / "data" / "catalog.json"
HF_OR_GH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
HTTP_URL = re.compile(r"^https://[^\s]+$")
KINDS = {"hf", "gh", "web"}
TIERS = {"core", "crown", "opt"}
METHODS = {"hf_snapshot", "hf_files", "git", "http", "docker", "pip", "manual"}
ITEM_FIELDS = (
    "id", "catalog_key", "suite", "name", "src", "kind", "license", "gb", "tier",
    "note", "include", "exclude", "leaf", "relpath", "download_url", "method",
    "started", "estimated", "gated", "category", "maker",
)
LICENSE_LABELS = {
    "apache-2.0": "Apache 2.0",
    "mit": "MIT",
    "bsd-3-clause": "BSD 3-Clause",
    "gpl-3.0": "GPL 3.0",
    "lgpl-3.0": "LGPL 3.0",
    "cc-by-4.0": "CC BY 4.0",
    "cc-by-sa-4.0": "CC BY-SA 4.0",
    "llama3": "Llama 3",
    "llama3.1": "Llama 3.1",
    "llama3.2": "Llama 3.2",
    "llama3.3": "Llama 3.3",
    "llama4": "Llama 4",
    "gemma": "Gemma",
    "qwen": "Qwen",
}
RELEASE_ASSET = re.compile(r"^https://github\.com/([^/\s]+/[^/\s]+)/releases/download/([^/\s]+)/([^/\s?#]+)$")
RELEASE_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,60}")
RELEASE_NOTE = re.compile(r"\s*Latest upstream release \S+\.(?=\s|$)")
MAX_NEW_ITEMS = 20
HF_LIST_LIMIT = 8
USER_AGENT = "offline-ai-archive-catalog-refresh/1.0"
SECTION_ORDER = {section_id: index for index, (section_id, _label) in enumerate(SECTIONS)}
MANUAL_ROOTS = ("10-glue/",)


def default_fetch(url: str):
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})  # noqa: S310
    with urlopen(request, timeout=30) as response:  # noqa: S310  # nosec B310
        return json.loads(response.read().decode())


def today_utc() -> str:
    return datetime.now(UTC).date().isoformat()


def bump_version(catalog: dict, today: str | None = None) -> str:
    """Raise version and verified_on to today, or today.N when today is already used."""
    today = today or today_utc()
    current = str(catalog.get("version") or "")
    if current == today:
        version = f"{today}.2"
    elif current.startswith(today + "."):
        try:
            suffix = int(current.split(".", 1)[1]) + 1
        except ValueError:
            suffix = 2
        version = f"{today}.{suffix}"
    elif version_key({"version": current}) > version_key({"version": today}):
        version = f"{today}.2"
    else:
        version = today
    catalog["version"] = version
    catalog["verified_on"] = today
    return version


def item_sort_key(item: dict) -> tuple:
    """Case-insensitive maker, then name, grouped by catalog section."""
    section = str(item.get("section") or "")
    return (
        SECTION_ORDER.get(section, len(SECTION_ORDER)),
        str(item.get("maker") or "").casefold(),
        str(item.get("name") or "").casefold(),
        str(item.get("id") or ""),
    )


def sort_catalog_items(catalog: dict) -> None:
    """Keep items alphabetical by maker and name inside each section."""
    items = catalog.get("items")
    if isinstance(items, list):
        catalog["items"] = sorted((item for item in items if isinstance(item, dict)), key=item_sort_key) + [
            item for item in items if not isinstance(item, dict)
        ]


def catalog_is_sorted(items: list) -> bool:
    keys = [item_sort_key(item) for item in items if isinstance(item, dict)]
    return keys == sorted(keys)


def relpath_key(rel: str) -> str:
    return str(rel or "").replace("\\", "/").strip("/").casefold()


def include_matches(path: str, pattern: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return fnmatch(path, pattern) or fnmatch(name, pattern)


def sibling_names(model: dict) -> list[str]:
    names = []
    for row in model.get("siblings") or []:
        if isinstance(row, dict) and row.get("rfilename"):
            names.append(str(row["rfilename"]))
    return names


def include_problems(item: dict, files: list[str]) -> list[str]:
    """Each include pattern must match at least one upstream file."""
    problems = []
    patterns = [str(pattern) for pattern in (item.get("include") or []) if str(pattern).strip()]
    if not patterns or not files:
        return problems
    item_id = str(item.get("id") or "?")
    for pattern in patterns:
        if not any(include_matches(path, pattern) for path in files):
            problems.append(f"Item {item_id} include pattern {pattern!r} matches no upstream files.")
    return problems


def license_label(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    return LICENSE_LABELS.get(text.lower(), text)


def validate_catalog(catalog) -> list[str]:
    """Schema and metadata problems. Empty list means the catalog is usable."""
    problems: list[str] = []
    feed = catalog_problem(catalog)
    if feed:
        problems.append(feed)
        if not isinstance(catalog, dict):
            return problems
    if not isinstance(catalog, dict):
        return problems or ["The catalog is not an object."]
    items = catalog.get("items")
    packs = catalog.get("packs")
    suites = catalog.get("suites")
    if not isinstance(items, list) or not isinstance(packs, list) or not isinstance(suites, list):
        return problems
    if not catalog.get("version"):
        problems.append("The catalog has no version.")
    if catalog.get("item_count") not in (None, len(items)):
        problems.append(f"item_count is {catalog.get('item_count')} but the catalog lists {len(items)} items.")
    suite_ids = set()
    suite_dirs = {}
    for row in suites:
        if not isinstance(row, dict) or "n" not in row or not row.get("dir"):
            problems.append("A suite is missing n or dir.")
            continue
        suite_ids.add(int(row["n"]))
        suite_dirs[int(row["n"])] = str(row["dir"])
    seen_ids: set[str] = set()
    seen_keys: set[str] = set()
    seen_rel: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            problems.append("An item is not an object.")
            continue
        item_id = str(item.get("id") or "")
        for field in ITEM_FIELDS:
            if field not in item:
                problems.append(f"Item {item_id or '?'} is missing {field}.")
        if item_id in seen_ids:
            problems.append(f"Item {item_id} is listed twice.")
        seen_ids.add(item_id)
        key = str(item.get("catalog_key") or "")
        if key:
            if key in seen_keys:
                problems.append(f"catalog_key {key} is listed twice.")
            seen_keys.add(key)
        if item.get("kind") not in KINDS:
            problems.append(f"Item {item_id} has kind {item.get('kind')!r}.")
        if item.get("tier") not in TIERS:
            problems.append(f"Item {item_id} has tier {item.get('tier')!r}.")
        if item.get("method") not in METHODS:
            problems.append(f"Item {item_id} has method {item.get('method')!r}.")
        try:
            suite = int(item.get("suite"))
        except (TypeError, ValueError):
            problems.append(f"Item {item_id} has no suite number.")
            suite = 0
        if suite and suite not in suite_ids:
            problems.append(f"Item {item_id} names unknown suite {suite}.")
        try:
            if float(item.get("gb")) < 0:
                problems.append(f"Item {item_id} has a negative size.")
        except (TypeError, ValueError):
            problems.append(f"Item {item_id} has no numeric gb.")
        if not str(item.get("license") or "").strip():
            problems.append(f"Item {item_id} has no license.")
        src = str(item.get("src") or "")
        if item.get("kind") in {"hf", "gh"} and src and not HF_OR_GH.fullmatch(src):
            problems.append(f"Item {item_id} has a malformed source {src}.")
        if item.get("method") == "http":
            url = str(item.get("download_url") or "")
            if not HTTP_URL.fullmatch(url):
                problems.append(f"Item {item_id} needs an https download_url.")
        rel = item.get("relpath")
        if not rel:
            problems.append(f"Item {item_id} has no relpath.")
        else:
            if safe_relative(str(rel)) is None:
                problems.append(f"Item {item_id} has a folder that leaves the archive.")
            key = relpath_key(str(rel))
            if key in seen_rel:
                problems.append(f"Item {item_id} reuses folder {rel} (same as {seen_rel[key]} on a case-insensitive disk).")
            else:
                seen_rel[key] = item_id
            expected_dir = suite_dirs.get(suite)
            path = str(rel).replace("\\", "/")
            in_suite = bool(expected_dir) and path.startswith(expected_dir + "/")
            in_manual_root = item.get("method") == "manual" and any(path.startswith(root) for root in MANUAL_ROOTS)
            if expected_dir and not in_suite and not in_manual_root:
                problems.append(f"Item {item_id} folder {rel} is outside suite dir {expected_dir}.")
        blob = json.dumps(item, ensure_ascii=False)
        if "\u2014" in blob or "\u2013" in blob:
            problems.append(f"Item {item_id} contains an em dash or en dash.")
    if items and not catalog_is_sorted(items):
        problems.append("Catalog items are not sorted alphabetically by maker and name within each section.")
    known_ids = {str(item.get("id")) for item in items if isinstance(item, dict)}
    pack_ids = set()
    numbers = []
    for pack in packs:
        if not isinstance(pack, dict) or not pack.get("id"):
            problems.append("A pack is missing an id.")
            continue
        if pack["id"] in pack_ids:
            problems.append(f"Pack {pack['id']} is listed twice.")
        pack_ids.add(pack["id"])
        numbers.append(pack.get("number"))
        for item_id in pack.get("item_ids") or []:
            if item_id not in known_ids:
                problems.append(f"Pack {pack['id']} names unknown item {item_id}.")
    if numbers and numbers != list(range(1, len(numbers) + 1)):
        problems.append("Pack numbers are not 1..N in order.")
    catalog_blob = json.dumps({"title": catalog.get("title"), "warnings": catalog.get("warnings")}, ensure_ascii=False)
    if "\u2014" in catalog_blob or "\u2013" in catalog_blob:
        problems.append("The catalog title or warnings contain an em dash or en dash.")
    return problems


def known_sources(catalog: dict) -> set[str]:
    found = set()
    for item in catalog.get("items") or []:
        src = str(item.get("src") or "").strip().lower()
        if src:
            found.add(src)
        url = str(item.get("download_url") or "").strip().lower()
        if url:
            found.add(url)
        name = str(item.get("name") or "").strip().lower()
        if name:
            found.add(name)
    return found


def known_hf_authors(catalog: dict) -> list[str]:
    authors = list(HF_AUTHORS)
    seen = {name.lower() for name in authors}
    for item in catalog.get("items") or []:
        if item.get("kind") != "hf":
            continue
        src = str(item.get("src") or "")
        if "/" in src:
            author = src.split("/", 1)[0]
            if author.lower() not in seen:
                authors.append(author)
                seen.add(author.lower())
    return authors


def suite_for_author(catalog: dict, author: str) -> tuple[int, str, str]:
    """Pick the suite, maker and category most used by this Hugging Face author."""
    counts: dict[int, int] = {}
    maker = author
    category = "open_weight_model"
    section = "open_weight_models"
    for item in catalog.get("items") or []:
        src = str(item.get("src") or "")
        if item.get("kind") == "hf" and src.lower().startswith(author.lower() + "/"):
            suite = int(item.get("suite") or 1)
            counts[suite] = counts.get(suite, 0) + 1
            maker = item.get("maker") or maker
            category = item.get("category") or category
            section = item.get("section") or section
    suite = max(counts, key=counts.get) if counts else 1
    return suite, str(maker), str(category), str(section)


def suite_dir(catalog: dict, suite: int) -> str:
    for row in catalog.get("suites") or []:
        if int(row.get("n") or 0) == int(suite):
            return str(row.get("dir") or "01-llms")
    return "01-llms"


def next_item_id(catalog: dict, suite: int) -> str:
    prefix = f"s{int(suite):02d}-"
    highest = 0
    for item in catalog.get("items") or []:
        item_id = str(item.get("id") or "")
        if item_id.startswith(prefix):
            try:
                highest = max(highest, int(item_id.split("-", 1)[1]))
            except ValueError:
                continue
    return f"{prefix}{highest + 1:03d}"


def next_pack_number(catalog: dict) -> int:
    numbers = [int(pack.get("number") or 0) for pack in catalog.get("packs") or []]
    return (max(numbers) if numbers else 0) + 1


def leaf_for(repo: str) -> str:
    name = repo.split("/")[-1]
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-._")
    return cleaned or "model"


def hf_license(model: dict) -> str:
    card = model.get("cardData") if isinstance(model.get("cardData"), dict) else {}
    raw = card.get("license") or model.get("license") or ""
    if isinstance(raw, list):
        raw = raw[0] if raw else ""
    return license_label(str(raw))


def hf_gated(model: dict) -> bool:
    gated = model.get("gated")
    return bool(gated) and gated is not False and str(gated).lower() not in {"false", "none", ""}


def hf_size_gb(model: dict) -> float:
    siblings = model.get("siblings") if isinstance(model.get("siblings"), list) else []
    total = 0
    for row in siblings:
        if isinstance(row, dict):
            total += int(row.get("size") or 0)
    if total:
        return round(total / 1_000_000_000, 1)
    used = model.get("usedStorage")
    if isinstance(used, (int, float)) and used > 0:
        return round(used / 1_000_000_000, 1)
    return 0.0


def new_hf_item(catalog: dict, model: dict, author: str) -> dict | None:
    repo = str(model.get("id") or model.get("modelId") or "")
    if not repo or "/" not in repo:
        return None
    license_name = hf_license(model)
    if not license_name:
        return None
    suite, maker, category, section = suite_for_author(catalog, author)
    leaf = leaf_for(repo)
    folder = suite_dir(catalog, suite)
    item_id = next_item_id(catalog, suite)
    name = repo.split("/")[-1]
    size = hf_size_gb(model)
    family = name.split("-")[0]
    return {
        "id": item_id,
        "catalog_key": f"{suite}:{name}",
        "suite": suite,
        "name": name,
        "src": repo,
        "kind": "hf",
        "license": license_name,
        "gb": size,
        "size_bytes_est": int(size * 1_000_000_000),
        "tier": "opt",
        "note": f"Added by catalog refresh from Hugging Face author {author}. Review the model card before you queue it.",
        "include": [],
        "exclude": [],
        "leaf": leaf,
        "relpath": f"{folder}/{leaf}",
        "download_url": None,
        "method": "hf_snapshot",
        "started": False,
        "estimated": size == 0,
        "gated": hf_gated(model),
        "companion_group": None,
        "bundles_companions": False,
        "packages": [],
        "docker_image": None,
        "helper_command": None,
        "source_command": None,
        "custom": False,
        "category": category,
        "maker": maker,
        "model_family": family,
        "related_makers": [maker],
        "related_models": [],
        "section": section,
        "tags": [],
    }


def add_pack_for(catalog: dict, item: dict) -> None:
    number = next_pack_number(catalog)
    catalog.setdefault("packs", []).append({
        "id": f"p{number:02d}",
        "number": number,
        "title": item["name"],
        "suite": item["suite"],
        "giant": float(item.get("gb") or 0) >= 80,
        "custom": False,
        "item_ids": [item["id"]],
        "gb": item.get("gb") or 0,
    })


def refresh_existing_hf(item: dict, model: dict) -> list[str]:
    """Update license, gated flag and size when upstream metadata changed."""
    changes = []
    license_name = hf_license(model)
    if license_name and license_name != item.get("license"):
        changes.append(f"{item['id']}: license {item.get('license')} -> {license_name}")
        item["license"] = license_name
    gated = hf_gated(model)
    if gated != bool(item.get("gated")):
        changes.append(f"{item['id']}: gated {item.get('gated')} -> {gated}")
        item["gated"] = gated
    size = hf_size_gb(model)
    if size and item.get("method") == "hf_snapshot" and abs(float(item.get("gb") or 0) - size) >= 0.5:
        changes.append(f"{item['id']}: gb {item.get('gb')} -> {size}")
        item["gb"] = size
        item["size_bytes_est"] = int(size * 1_000_000_000)
        item["estimated"] = False
    return changes


def release_repo(item: dict) -> str:
    """The GitHub owner/repo a row comes from, or an empty string for every other row."""
    if item.get("method") == "git" and item.get("kind") == "gh":
        return str(item.get("src") or "")
    if item.get("method") == "http":
        match = RELEASE_ASSET.match(str(item.get("download_url") or ""))
        return match.group(1) if match else ""
    return ""


def retag(text: str, old: str, new: str) -> str:
    """Swap one release tag, or its bare version, for another as a whole word."""
    for before, after in {old: new, old.removeprefix("v"): new.removeprefix("v")}.items():
        text = re.sub(rf"(?<![A-Za-z0-9.]){re.escape(before)}(?![A-Za-z0-9]|\.\d)", lambda _match, value=after: value, text)
    return text


def github_release_update(item: dict, release: dict) -> tuple[list[str], str]:
    """Move one row to a newer release. Returns the changes, or why the row was left alone.

    A release file moves only when the new release lists the same file under the new tag.
    The saved path (relpath) stays as it is, because archives that already hold the file
    look for it there.
    """
    tag = str(release.get("tag_name") or "")
    if not RELEASE_TAG.fullmatch(tag):
        return [], ""
    if item.get("method") == "git":
        note = RELEASE_NOTE.sub("", str(item.get("note") or "")).strip()
        note = f"{note} Latest upstream release {tag}.".strip()
        if note == item.get("note"):
            return [], ""
        item["note"] = note
        return [f"{item['id']}: noted release {tag}"], ""
    current = str(item.get("download_url") or "")
    match = RELEASE_ASSET.match(current)
    if not match:
        return [], ""
    repo, old_tag, old_file = match.groups()
    if old_tag == tag:
        return [], ""
    wanted = retag(old_file, old_tag, tag)
    new_url = f"https://github.com/{repo}/releases/download/{tag}/{wanted}"
    assets = [row for row in release.get("assets") or [] if isinstance(row, dict)]
    asset = next((row for row in assets if str(row.get("browser_download_url") or "").lower() == new_url.lower()), None)
    if asset is None:
        return [], f"{item['id']}: release {tag} has no file named {wanted}, kept {old_tag}"
    item["download_url"] = new_url
    item["src"] = str(item.get("src") or "").replace(f"/releases/tag/{old_tag}", f"/releases/tag/{tag}")
    for field in ("name", "catalog_key"):
        item[field] = retag(str(item.get(field) or ""), old_tag, tag)
    if item.get("source_command"):
        item["source_command"] = str(item["source_command"]).replace(current, new_url)
    size = int(asset.get("size") or 0)
    if size > 0:
        item["gb"] = round(size / 1_000_000_000, 3)
        item["size_bytes_est"] = size
    return [f"{item['id']}: release {old_tag} -> {tag} ({wanted})"], ""


def collect_and_apply(catalog: dict, fetch, *, add_new: bool = True) -> dict:
    """Look up upstream sources, apply safe updates, return a report."""
    report = {
        "new_items": [],
        "updated_items": [],
        "skipped": [],
        "errors": [],
        "checked_hf": 0,
        "checked_github": 0,
        "include_errors": [],
    }
    known = known_sources(catalog)
    authors = known_hf_authors(catalog)

    for item in list(catalog.get("items") or []):
        if item.get("kind") != "hf" or not item.get("src"):
            continue
        url = f"https://huggingface.co/api/models/{item['src']}"
        try:
            model = fetch(url)
        except Exception as exc:  # noqa: BLE001
            report["errors"].append(f"{item['src']}: {exc.__class__.__name__}")
            continue
        report["checked_hf"] += 1
        if not isinstance(model, dict):
            continue
        files = sibling_names(model)
        report["include_errors"].extend(include_problems(item, files))
        changes = refresh_existing_hf(item, model)
        if changes:
            report["updated_items"].extend(changes)

    if add_new:
        for author in authors:
            if len(report["new_items"]) >= MAX_NEW_ITEMS:
                break
            url = f"https://huggingface.co/api/models?author={author}&sort=lastModified&limit={HF_LIST_LIMIT}&full=true"
            try:
                rows = fetch(url)
            except Exception as exc:  # noqa: BLE001
                report["errors"].append(f"author {author}: {exc.__class__.__name__}")
                continue
            if not isinstance(rows, list):
                continue
            for row in rows:
                if len(report["new_items"]) >= MAX_NEW_ITEMS:
                    break
                if not isinstance(row, dict):
                    continue
                repo = str(row.get("id") or row.get("modelId") or "")
                if not repo or repo.lower() in known:
                    continue
                item = new_hf_item(catalog, row, author)
                if item is None:
                    report["skipped"].append(f"{repo}: no license on the model card")
                    continue
                if any(relpath_key(str(existing.get("relpath") or "")) == relpath_key(item["relpath"]) for existing in catalog["items"]):
                    report["skipped"].append(f"{repo}: folder {item['relpath']} is already used")
                    continue
                catalog["items"].append(item)
                add_pack_for(catalog, item)
                known.add(repo.lower())
                known.add(item["name"].lower())
                report["new_items"].append({"id": item["id"], "src": repo, "name": item["name"]})

    for repo in GH_REPOS:
        try:
            release = fetch(f"https://api.github.com/repos/{repo}/releases/latest")
        except Exception as exc:  # noqa: BLE001
            report["errors"].append(f"{repo}: {exc.__class__.__name__}")
            continue
        report["checked_github"] += 1
        if not isinstance(release, dict):
            continue
        tag = str(release.get("tag_name") or "")
        matched = False
        for item in catalog.get("items") or []:
            if release_repo(item).lower() != repo.lower():
                continue
            matched = True
            changes, skipped = github_release_update(item, release)
            report["updated_items"].extend(changes)
            if skipped:
                report["skipped"].append(skipped)
        if tag and not matched:
            report["skipped"].append(f"{repo} {tag}: no catalog row matched this runtime")

    sort_catalog_items(catalog)
    catalog["item_count"] = len(catalog.get("items") or [])
    return report


def write_catalog(path: Path, catalog: dict) -> None:
    sort_catalog_items(catalog)
    path.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def refresh(
    catalog: dict,
    fetch=None,
    *,
    today: str | None = None,
    add_new: bool = True,
) -> tuple[dict, dict]:
    problems = validate_catalog(catalog)
    if problems:
        return catalog, {"ok": False, "problems": problems, "changed": False}
    fetch = fetch or default_fetch
    working = json.loads(json.dumps(catalog))
    report = collect_and_apply(working, fetch, add_new=add_new)
    if report.get("include_errors"):
        return catalog, {"ok": False, "problems": list(report["include_errors"]), "changed": False, **report}
    changed = bool(report["new_items"] or report["updated_items"])
    if changed:
        bump_version(working, today)
        working["item_count"] = len(working["items"])
        problems = validate_catalog(working)
        if problems:
            return catalog, {"ok": False, "problems": problems, "changed": False, **report}
    report.update({
        "ok": True,
        "changed": changed,
        "version": working.get("version"),
        "problems": [],
        "item_count": working.get("item_count"),
    })
    return working, report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--catalog", default=str(CATALOG_PATH))
    parser.add_argument("--write", action="store_true", help="Write the catalog when updates are found")
    parser.add_argument("--validate-only", action="store_true", help="Validate schema and metadata, then exit")
    parser.add_argument("--no-new", action="store_true", help="Refresh existing rows only; do not add new models")
    parser.add_argument("--today", help="Override the version date (YYYY-MM-DD)")
    parser.add_argument("--report", help="Write the JSON report to this path")
    args = parser.parse_args(argv)
    path = Path(args.catalog)
    catalog = json.loads(path.read_text(encoding="utf-8"))
    if args.validate_only:
        problems = validate_catalog(catalog)
        if problems:
            print("Catalog validation failed:", file=sys.stderr)
            for problem in problems:
                print(f"  {problem}", file=sys.stderr)
            return 1
        print(f"Catalog {catalog.get('version')} is valid ({len(catalog.get('items') or [])} items).")
        return 0
    updated, report = refresh(catalog, today=args.today, add_new=not args.no_new)
    if args.report:
        Path(args.report).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if not report.get("ok"):
        print("Catalog refresh failed validation:", file=sys.stderr)
        for problem in report.get("problems") or []:
            print(f"  {problem}", file=sys.stderr)
        return 1
    print(json.dumps({key: report[key] for key in ("ok", "changed", "version", "item_count", "new_items", "updated_items", "skipped", "errors") if key in report}, indent=2))
    if args.write and report.get("changed"):
        write_catalog(path, updated)
        print(f"Wrote {path} version {updated.get('version')}.")
    elif not report.get("changed"):
        print("No catalog updates found.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
