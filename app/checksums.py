"""Upstream checksum lookup for Hugging Face LFS and GitHub release assets."""

from __future__ import annotations

import hashlib
import json
import re
from fnmatch import fnmatch
from pathlib import Path
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from app.paths import join_path

HF_HOSTS = frozenset({"huggingface.co", "hf.co"})
MAX_TREE_PAGES = 200
_NEXT_LINK = re.compile(r'<([^>]+)>\s*;\s*rel="?next"?')


def _is_hf(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and (parts.hostname or "").lower() in HF_HOSTS


def _next_link(header: str | None) -> str | None:
    match = _NEXT_LINK.search(header or "")
    return match.group(1) if match else None


def default_fetch(url: str, token: str | None = None):
    """GET JSON. A Hugging Face file listing is followed through every page."""
    rows: list = []
    pages = 0
    while url:
        headers = {"User-Agent": "offline-ai-archive/1.0", "Accept": "application/vnd.github+json"}
        if token and _is_hf(url):
            headers["Authorization"] = f"Bearer {token}"
        request = Request(url, headers=headers)  # noqa: S310 - https URLs built by this module
        with urlopen(request, timeout=30) as response:  # noqa: S310
            raw = response.read().decode()
            link = response.headers.get("Link")
        if url.endswith(".sha256"):
            return {"text": raw[:4096]}
        body = json.loads(raw)
        if not isinstance(body, list):
            return body
        rows.extend(body)
        pages += 1
        following = _next_link(link)
        # Only follow pages on the same Hugging Face host, so the token never leaves it.
        if not following or pages >= MAX_TREE_PAGES or not _is_hf(following) or not _is_hf(url):
            break
        url = following
    return rows


def tree_ref(item: dict) -> str:
    """The revision a file listing should describe: the pin, then the recorded revision, then main."""
    for key in ("pinned_revision", "resolved_revision"):
        value = str(item.get(key) or "").strip()
        if value and not value.startswith("-"):
            return value
    return "main"


def upstream_files(item: dict, fetch, token: str | None = None) -> list[dict]:
    method = item.get("method") or ""
    if method.startswith("hf") and "/" in (item.get("src") or "") and not str(item.get("src")).startswith("http"):
        return _hf_files(item, fetch, token)
    url = item.get("download_url") or ""
    if "github.com/" in url and "/releases/download/" in url:
        return _github_asset(item, fetch)
    if _is_kiwix(url):
        return _kiwix_file(item, url, fetch)
    return []


def _is_kiwix(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and (parts.hostname or "").lower() == "download.kiwix.org" and parts.path.endswith(".zim")


_HEX64 = re.compile(r"\b([A-Fa-f0-9]{64})\b")


def _kiwix_file(item: dict, url: str, fetch) -> list[dict]:
    """Kiwix publishes a .sha256 file next to every ZIM."""
    body = fetch(url + ".sha256", None)
    text = body.get("text") if isinstance(body, dict) else body if isinstance(body, str) else ""
    match = _HEX64.search(text or "")
    if not match:
        return []
    name = Path(urlsplit(url).path).name
    return [{"path": name, "sha256": match.group(1).lower(), "oid": "", "size": int(item.get("size_bytes_est") or 0), "source": "kiwix"}]


def _hf_files(item: dict, fetch, token: str | None) -> list[dict]:
    repo = item["src"]
    ref = quote(tree_ref(item), safe="")
    tree = fetch(f"https://huggingface.co/api/models/{repo}/tree/{ref}?recursive=1", token)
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
        status = "unverified"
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
        from app.util import atomic_write_json

        self.data[item_id] = payload
        atomic_write_json(self.path, self.data)
