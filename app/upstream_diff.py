"""Compare an archived download with what upstream has now, before anything is fetched.

Hugging Face items compare the Hub's file listings at the archived commit and at the newest
commit, so nothing is hashed locally. Git clones list the commits and files between the
archived commit and upstream HEAD from the GitHub compare API. GitHub release files compare
the asset name, size and digest. Docker images compare the saved digest with the registry.
An update fetches only what changed. Nothing local is ever deleted: files that upstream
removed are reported and left alone.
"""

from __future__ import annotations

import re
from pathlib import Path

from app.checksums import _hf_files, local_path
from app.paths import join_path
from app.revisions import _call, baseline_revision, upstream_head

MAX_COMMITS = 50
RELEASE_URL = re.compile(r"^https://github\.com/([^/\s]+/[^/\s]+)/releases/download/([^/\s]+)/([^/\s?#]+)$")


class DiffError(Exception):
    pass


class NotComparable(DiffError):
    """The item has no upstream this app can compare. Any other DiffError is a lookup that failed."""


def _listing(item: dict, revision: str, fetch, token: str | None) -> dict[str, dict]:
    probe = {**item, "pinned_revision": revision, "resolved_revision": revision}
    return {row["path"]: row for row in _hf_files(probe, fetch, token)}


def _identity(row: dict) -> str:
    return str(row.get("sha256") or row.get("oid") or "")


def diff_item(item: dict, record: dict | None, base_dir: str, fetch, token: str | None = None) -> dict:
    method = item.get("method") or ""
    if fetch is None:
        raise DiffError("No upstream lookup is configured.")
    if method == "git":
        return _diff_git(item, record, base_dir, fetch)
    if method == "http":
        return _diff_release(item, record, base_dir, fetch)
    if method == "docker":
        return _diff_docker(item, record, base_dir, fetch)
    src = str(item.get("src") or "")
    if method not in {"hf_snapshot", "hf_files"} or "/" not in src or src.startswith("http"):
        raise NotComparable("Only Hugging Face, git, GitHub release and Docker items can be compared with upstream.")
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
        "method": "hf",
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


def _result(item: dict, method: str, baseline: str, latest: str, **parts) -> dict:
    rows = {key: list(parts.get(key) or []) for key in ("added", "changed", "removed", "missing")}
    fetch_rows = rows["added"] + rows["changed"] + rows["missing"]
    out = {
        "id": item["id"],
        "method": method,
        "baseline_revision": baseline,
        "latest_revision": latest,
        "up_to_date": not fetch_rows and baseline == latest,
        **rows,
        "bytes_to_fetch": sum(int(row.get("size") or 0) for row in fetch_rows),
        "files_to_fetch": len(fetch_rows),
        "note": parts.get("note") or "",
    }
    for key in ("commits", "commits_total", "release_tag", "url", "image"):
        if key in parts:
            out[key] = parts[key]
    return out


def _dest(base_dir: str, item: dict) -> Path:
    return Path(join_path(base_dir, item.get("relpath") or item["id"]))


def _diff_git(item: dict, record: dict | None, base_dir: str, fetch) -> dict:
    src = str(item.get("src") or "")
    if "/" not in src or src.startswith("http"):
        raise NotComparable("Only GitHub repos can be compared commit by commit.")
    baseline = baseline_revision(item, record)
    head = upstream_head(item, fetch)
    if head.get("error") or not head.get("sha"):
        raise DiffError(head.get("error") or "GitHub did not return a commit.")
    latest = head["sha"]
    present = (_dest(base_dir, item) / ".git").exists()
    if not baseline:
        missing = [] if present else [{"path": src, "size": int(item.get("size_bytes_est") or 0)}]
        note = "No archived commit is recorded, so the clone is compared with upstream HEAD only."
        return _result(item, "git", "", latest, missing=missing, commits=[], commits_total=0, note=note)
    if baseline == latest:
        missing = [] if present else [{"path": src, "size": int(item.get("size_bytes_est") or 0)}]
        return _result(item, "git", baseline, latest, missing=missing, commits=[], commits_total=0)
    info = _call(fetch, f"https://api.github.com/repos/{src}/compare/{baseline}...{latest}", None)
    if not isinstance(info, dict):
        raise DiffError("GitHub did not return a comparison for these commits.")
    commits = []
    for entry in (info.get("commits") or [])[-MAX_COMMITS:]:
        if not isinstance(entry, dict):
            continue
        message = str((entry.get("commit") or {}).get("message") or "").splitlines()
        commits.append({"sha": str(entry.get("sha") or "")[:12], "subject": (message[0] if message else "")[:200]})
    added, changed, removed = [], [], []
    for row in info.get("files") or []:
        if not isinstance(row, dict) or not row.get("filename"):
            continue
        entry = {"path": str(row["filename"]), "size": 0}
        status = row.get("status")
        if status == "added":
            added.append(entry)
        elif status == "removed":
            removed.append(entry)
        else:
            changed.append(entry)
    total = int(info.get("total_commits") or len(commits))
    note = "Applying fetches the new commits and checks out upstream HEAD. Nothing is deleted from history."
    if total > len(commits):
        note += f" Showing the newest {len(commits)} of {total} commits."
    return _result(item, "git", baseline, latest, added=added, changed=changed, removed=removed, commits=commits, commits_total=total, note=note)


def release_parts(url: str) -> tuple[str, str, str] | None:
    match = RELEASE_URL.match(url or "")
    return (match.group(1), match.group(2), match.group(3)) if match else None


def _diff_release(item: dict, record: dict | None, base_dir: str, fetch) -> dict:
    record = record or {}
    url = str(record.get("upstream_url") or item.get("download_url") or item.get("src") or "")
    parts = release_parts(url)
    if parts is None:
        raise NotComparable("Only GitHub release files can be compared with upstream.")
    repo, tag, name = parts
    info = _call(fetch, f"https://api.github.com/repos/{repo}/releases/latest", None)
    if not isinstance(info, dict) or not info.get("tag_name"):
        raise DiffError("GitHub did not return a latest release for this repo.")
    latest_tag = str(info["tag_name"])
    asset = next((row for row in info.get("assets") or [] if isinstance(row, dict) and row.get("name") == name), None)
    present = _dest(base_dir, item).is_file()
    baseline = str(record.get("asset_digest") or tag)
    if asset is None:
        note = f"The latest release ({latest_tag}) has no file named {name}, so there is nothing to update to."
        return _result(item, "http", baseline, baseline, release_tag=latest_tag, url=url, note=note)
    new_url = str(asset.get("browser_download_url") or "")
    if release_parts(new_url) is None or not new_url.startswith(f"https://github.com/{repo}/releases/download/"):
        raise DiffError("GitHub returned a download address outside this repo's releases.")
    digest = str(asset.get("digest") or "")
    latest = digest or latest_tag
    entry = {"path": name, "size": int(asset.get("size") or 0)}
    same_tag = latest_tag == tag
    same_digest = not digest or not record.get("asset_digest") or digest == record.get("asset_digest")
    if same_tag and same_digest:
        # Same tag and no digest change: the archived file is this release file.
        return _result(item, "http", latest, latest, missing=[] if present else [entry], release_tag=latest_tag, url=new_url)
    changed = [{**entry, "old_size": int(record.get("bytes_total") or item.get("size_bytes_est") or 0), "old_tag": tag}]
    note = f"Release {tag} becomes {latest_tag}." if not same_tag else "The release file was replaced upstream under the same tag."
    return _result(item, "http", baseline, latest, changed=changed, release_tag=latest_tag, url=new_url, note=note)


def _diff_docker(item: dict, record: dict | None, base_dir: str, fetch) -> dict:
    image = str(item.get("docker_image") or "")
    if not image:
        raise NotComparable("No Docker image on this item.")
    baseline = baseline_revision(item, record)
    head = upstream_head(item, fetch)
    if head.get("error") or not head.get("sha"):
        raise DiffError(head.get("error") or "The registry did not return an image digest.")
    latest = head["sha"]
    entry = {"path": image.split("@")[0], "size": int(item.get("size_bytes_est") or 0)}
    present = _dest(base_dir, item).is_file()
    if baseline and baseline == latest:
        return _result(item, "docker", baseline, latest, missing=[] if present else [entry], image=entry["path"])
    if not baseline:
        note = "No saved digest is recorded, so the image is saved again at the registry digest."
        return _result(item, "docker", "", latest, missing=[entry], image=entry["path"], note=note)
    note = "Applying pulls the image at the new digest and saves it over the old image file once it finishes."
    return _result(item, "docker", baseline, latest, changed=[entry], image=entry["path"], note=note)


def update_plan(diff: dict) -> dict:
    method = diff.get("method") or "hf"
    rows = diff["added"] + diff["changed"] + diff["missing"]
    if method == "git":
        fetch_needed = bool(rows) or diff["baseline_revision"] != diff["latest_revision"]
        return {"method": "git", "revision": diff["latest_revision"], "include": [], "files": len(rows), "bytes": diff["bytes_to_fetch"], "fetch": fetch_needed}
    if method == "http":
        plan = {"method": "http", "revision": diff["latest_revision"], "include": [], "files": len(rows), "bytes": diff["bytes_to_fetch"], "fetch": bool(rows)}
        if rows:
            plan["url"] = diff.get("url")
        return plan
    if method == "docker":
        rows_bytes = diff["bytes_to_fetch"]
        return {"method": "docker", "revision": diff["latest_revision"], "include": [], "files": len(rows), "bytes": rows_bytes, "fetch": bool(rows)}
    paths = [row["path"] for row in rows]
    return {"revision": diff["latest_revision"], "include": [_escape(path) for path in paths], "files": len(paths), "bytes": diff["bytes_to_fetch"]}
