"""Upstream checksum lookup for Hugging Face LFS and GitHub release assets."""

from __future__ import annotations

import hashlib
import json
import re
from fnmatch import fnmatch
from pathlib import Path
from urllib.request import Request, urlopen

from app.paths import join_path


def default_fetch(url: str, token: str | None = None):
    headers = {"User-Agent": "offline-ai-archive/1.0", "Accept": "application/vnd.github+json"}
    if token and "huggingface.co" in url:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, headers=headers)
    with urlopen(request, timeout=30) as response:  # noqa: S310
        return json.loads(response.read().decode())


def upstream_files(item: dict, fetch, token: str | None = None) -> list[dict]:
    method = item.get("method") or ""
    if method.startswith("hf") and "/" in (item.get("src") or "") and not str(item.get("src")).startswith("http"):
        return _hf_files(item, fetch, token)
    url = item.get("download_url") or ""
    if "github.com/" in url and "/releases/download/" in url:
        return _github_asset(item, fetch)
    return []


def _hf_files(item: dict, fetch, token: str | None) -> list[dict]:
    repo = item["src"]
    tree = fetch(f"https://huggingface.co/api/models/{repo}/tree/main?recursive=1", token)
    if not isinstance(tree, list):
        return []
    patterns = list(item.get("include") or [])
    rows = []
    for entry in tree:
        if not isinstance(entry, dict) or entry.get("type") == "directory":
            continue
        path = entry.get("path") or entry.get("rfilename") or ""
        if not path:
            continue
        if patterns and not any(fnmatch(path, pattern) or fnmatch(Path(path).name, pattern) for pattern in patterns):
            continue
        lfs = entry.get("lfs") or {}
        sha = lfs.get("sha256") or ""
        oid = lfs.get("oid") or entry.get("oid") or ""
        if not sha and isinstance(oid, str) and oid.startswith("sha256:"):
            sha = oid.split(":", 1)[1]
        rows.append({
            "path": path,
            "sha256": sha,
            "oid": oid,
            "size": int(entry.get("size") or lfs.get("size") or 0),
            "source": "huggingface",
        })
    return rows


def _github_asset(item: dict, fetch) -> list[dict]:
    url = item.get("download_url") or ""
    match = re.search(r"github\.com/([^/]+)/([^/]+)/releases/download/([^/]+)/([^/?#]+)", url)
    if not match:
        return []
    owner, repo, tag, filename = match.groups()
    release = fetch(f"https://api.github.com/repos/{owner}/{repo}/releases/tags/{tag}", None)
    if not isinstance(release, dict):
        return []
    wanted = None
    sums = {}
    for asset in release.get("assets") or []:
        name = asset.get("name") or ""
        if name == filename:
            wanted = asset
        if name.upper().startswith("SHA256"):
            sums[name] = asset.get("browser_download_url")
    sha = ""
    if wanted:
        digest = wanted.get("digest") or ""
        if isinstance(digest, str) and digest.startswith("sha256:"):
            sha = digest.split(":", 1)[1]
    return [{
        "path": filename,
        "sha256": sha,
        "oid": "",
        "size": int((wanted or {}).get("size") or 0),
        "source": "github",
        "sums_url": next(iter(sums.values()), ""),
    }]


def local_path(base_dir: str, item: dict, relative_name: str | None = None) -> Path | None:
    rel = item.get("relpath") or ""
    if not rel:
        return None
    target = Path(join_path(base_dir, rel))
    if relative_name and target.is_dir():
        target = target / relative_name
    return target


def local_sha256(base_dir: str, item: dict, relative_name: str | None = None) -> str:
    target = local_path(base_dir, item, relative_name)
    if target is None or not target.is_file():
        return ""
    digest = hashlib.sha256()
    with target.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_item(item: dict, base_dir: str, fetch, token: str | None = None, compute_local: bool = False) -> dict:
    files = upstream_files(item, fetch, token)
    rows = []
    for entry in files:
        present = False
        path = local_path(base_dir, item, entry["path"])
        present = bool(path and path.is_file())
        local = local_sha256(base_dir, item, entry["path"]) if compute_local and present else ""
        upstream = (entry.get("sha256") or "").lower()
        if local and upstream:
            status = "match" if local.lower() == upstream else "mismatch"
        elif upstream and not present:
            status = "source_ready"
        elif upstream and present and not local:
            status = "verify_local"
        elif local and not upstream:
            status = "local_only"
        else:
            status = "unknown"
        rows.append({**entry, "local_sha256": local, "present": present, "status": status})
    if not rows:
        local = local_sha256(base_dir, item) if compute_local else ""
        rows.append({
            "path": item.get("relpath") or item.get("name") or "",
            "sha256": "",
            "oid": "",
            "size": int(item.get("size_bytes_est") or 0),
            "source": "",
            "local_sha256": local,
            "status": "local_only" if local else "unknown",
        })
    return {"id": item.get("id"), "name": item.get("name"), "files": rows}


def checksum_outcome(report: dict) -> dict:
    """Classify a verify_item report. Only an upstream digest that disagrees fails."""
    files = list((report or {}).get("files") or [])
    mismatches = [row for row in files if row.get("status") == "mismatch"]
    matches = [row for row in files if row.get("status") == "match"]
    if mismatches:
        status = "mismatch"
        ok = False
    elif matches:
        status = "verified"
        ok = True
    else:
        status = "skipped"
        ok = True
    return {"ok": ok, "status": status, "mismatches": mismatches, "matches": matches}


class ChecksumCache:
    def __init__(self, path: Path):
        self.path = path
        self.data = {}
        if path.exists():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.data = {}

    def get(self, item_id: str):
        return self.data.get(item_id)

    def put(self, item_id: str, payload: dict) -> None:
        self.data[item_id] = payload
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data), encoding="utf-8")
