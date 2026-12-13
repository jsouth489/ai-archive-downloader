"""Compare an archived Hugging Face download with the current upstream repo, file by file.

The comparison uses the Hub's file listings at the archived commit and at the newest
commit, so nothing is hashed locally. An update fetches only files that were added or
changed upstream, or that are missing on disk. Nothing local is ever deleted: files that
upstream removed are reported and left alone.
"""

from __future__ import annotations

from app.checksums import _hf_files, local_path
from app.revisions import baseline_revision, upstream_head


class DiffError(Exception):
    pass


def _listing(item: dict, revision: str, fetch, token: str | None) -> dict[str, dict]:
    probe = {**item, "pinned_revision": revision, "resolved_revision": revision}
    return {row["path"]: row for row in _hf_files(probe, fetch, token)}


def _identity(row: dict) -> str:
    return str(row.get("sha256") or row.get("oid") or "")


def diff_item(item: dict, record: dict | None, base_dir: str, fetch, token: str | None = None) -> dict:
    method = item.get("method") or ""
    src = str(item.get("src") or "")
    if method not in {"hf_snapshot", "hf_files"} or "/" not in src or src.startswith("http"):
        raise DiffError("Only Hugging Face items can be compared file by file.")
    if fetch is None:
        raise DiffError("No upstream lookup is configured.")
    baseline = baseline_revision(item, record)
    head = upstream_head(item, fetch, token)
    if head.get("error") or not head.get("sha"):
        raise DiffError(head.get("error") or "Hugging Face did not return a commit.")
    latest = head["sha"]
    new = _listing(item, latest, fetch, token)
    old = _listing(item, baseline, fetch, token) if baseline and baseline != latest else ({} if not baseline else new)
    added, changed, removed, missing = [], [], [], []
    for path, row in sorted(new.items()):
        before = old.get(path)
        target = local_path(base_dir, item, path)
        present = bool(target and target.is_file())
        entry = {"path": path, "size": int(row.get("size") or 0)}
        if before is None and baseline:
            added.append(entry)
        elif before is not None and _identity(before) != _identity(row):
            changed.append({**entry, "old_size": int(before.get("size") or 0)})
        elif not present:
            missing.append(entry)
    for path, row in sorted(old.items()):
        if path not in new:
            removed.append({"path": path, "size": int(row.get("size") or 0)})
    fetch_rows = added + changed + missing
    return {
        "id": item["id"],
        "baseline_revision": baseline,
        "latest_revision": latest,
        "up_to_date": not fetch_rows and baseline == latest,
        "added": added,
        "changed": changed,
        "removed": removed,
        "missing": missing,
        "bytes_to_fetch": sum(row["size"] for row in fetch_rows),
        "files_to_fetch": len(fetch_rows),
        "note": "Files removed upstream stay in your archive. Nothing is deleted." if removed else "",
    }


def _escape(path: str) -> str:
    """hf --include reads glob patterns, so brackets and wildcards in a real name are escaped."""
    out = []
    for ch in path:
        out.append(f"[{ch}]" if ch in "[]*?" else ch)
    return "".join(out)


def update_plan(diff: dict) -> dict:
    paths = [row["path"] for row in diff["added"] + diff["changed"] + diff["missing"]]
    return {"revision": diff["latest_revision"], "include": [_escape(path) for path in paths], "files": len(paths), "bytes": diff["bytes_to_fetch"]}
