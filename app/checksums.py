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
from app.util import hf_api_root

HF_HOSTS = frozenset({"huggingface.co", "hf.co"})
MAX_TREE_PAGES = 200
MAX_TEXT_BYTES = 1024 * 1024
_NEXT_LINK = re.compile(r'<([^>]+)>\s*;\s*rel="?next"?')


def _is_hf(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and (parts.hostname or "").lower() in HF_HOSTS


def _next_link(header: str | None) -> str | None:
    match = _NEXT_LINK.search(header or "")
    return match.group(1) if match else None


_GHCR_MANIFEST = re.compile(r"^https://ghcr\.io/v2/([a-z0-9][a-z0-9._/-]*)/manifests/([A-Za-z0-9_][A-Za-z0-9._-]{0,127})$")
MANIFEST_ACCEPT = ", ".join((
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
))


def ghcr_manifest_digest(url: str) -> dict:
    """The digest GHCR reports for a tag, read from the Docker-Content-Digest header.

    Public images need an anonymous pull token first. Nothing here talks to Docker Hub.
    """
    match = _GHCR_MANIFEST.match(url)
    if not match:
        return {}
    name = match.group(1)
    token_url = f"https://ghcr.io/token?scope=repository:{quote(name, safe='/')}:pull"
    with urlopen(Request(token_url, headers={"User-Agent": "offline-ai-archive/1.0"}), timeout=30) as response:  # noqa: S310  # nosec B310
        token = json.loads(response.read(MAX_TEXT_BYTES).decode("utf-8", errors="replace")).get("token") or ""
    headers = {"User-Agent": "offline-ai-archive/1.0", "Accept": MANIFEST_ACCEPT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, headers=headers, method="HEAD")  # noqa: S310
    with urlopen(request, timeout=30) as response:  # noqa: S310  # nosec B310
        digest = response.headers.get("Docker-Content-Digest") or ""
    return {"digest": digest} if digest.startswith("sha256:") else {}


def default_fetch(url: str, token: str | None = None):
    """GET JSON. A Hugging Face file listing is followed through every page."""
    if url.startswith("https://ghcr.io/v2/"):
        return ghcr_manifest_digest(url)
    rows: list = []
    pages = 0
    while url:
        headers = {"User-Agent": "offline-ai-archive/1.0", "Accept": "application/vnd.github+json"}
        if token and _is_hf(url):
            headers["Authorization"] = f"Bearer {token}"
        request = Request(url, headers=headers)  # noqa: S310 - https URLs built by this module
        with urlopen(request, timeout=30) as response:  # noqa: S310  # nosec B310
            raw = response.read(MAX_TEXT_BYTES + 1).decode("utf-8", errors="replace")
            link = response.headers.get("Link")
        if url.endswith(".sha256"):
            return {"text": raw[:4096]}
        try:
            body = json.loads(raw)
        except ValueError:
            # Checksum files such as SHA256SUMS are plain text.
            return {"text": raw[:MAX_TEXT_BYTES]}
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
    if item.get("source") == "civitai":
        from app.sources import civitai

        return civitai.upstream_files(item)
    if method in {"modelscope", "ollama"}:
        from app.sources import modelscope, ollama

        return (modelscope if method == "modelscope" else ollama).upstream_files(item, fetch)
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
    tree = fetch(f"https://huggingface.co/api/{hf_api_root(item)}/{repo}/tree/{ref}?recursive=1", token)
    if not isinstance(tree, list):
        return []
    patterns = list(item.get("include") or [])
    skipped = list(item.get("exclude") or [])
    rows = []
    for entry in tree:
        if not isinstance(entry, dict) or entry.get("type") == "directory":
            continue
        path = entry.get("path") or entry.get("rfilename") or ""
        if not path:
            continue
        if patterns and not any(fnmatch(path, pattern) or fnmatch(Path(path).name, pattern) for pattern in patterns):
            continue
        if skipped and any(fnmatch(path, pattern) or fnmatch(Path(path).name, pattern) for pattern in skipped):
            continue  # the download leaves these out, so they are not owed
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


_SUMS_NAMES = re.compile(r"^(sha256sums?|checksums?|sha256-?checksums?)(\.txt|\.sha256)?$", re.IGNORECASE)
_SUMS_LINE = re.compile(r"^([A-Fa-f0-9]{64})\s+\*?(.+?)\s*$")
_BSD_LINE = re.compile(r"^SHA256\s*\((.+)\)\s*=\s*([A-Fa-f0-9]{64})\s*$", re.IGNORECASE)


def sums_candidates(assets: list[dict], filename: str) -> list[dict]:
    """Checksum assets worth reading for one file: its own .sha256 first, then a shared list."""
    own = []
    shared = []
    for asset in assets:
        name = str(asset.get("name") or "")
        lowered = name.lower()
        if lowered in {filename.lower() + suffix for suffix in (".sha256", ".sha256sum", ".sha256.txt")}:
            own.append(asset)
        elif _SUMS_NAMES.match(name) or (lowered.startswith("sha256") and not lowered.endswith((".sig", ".asc", ".pem"))):
            shared.append(asset)
    return own + shared


def parse_sums(text: str, filename: str, single: bool = False) -> str:
    """Find the SHA-256 for filename in a checksum list. A file-specific list may hold just the hex."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip() and not line.lstrip().startswith("#")]
    for line in lines:
        match = _SUMS_LINE.match(line)
        if match and Path(match.group(2).strip().replace("\\", "/")).name == filename:
            return match.group(1).lower()
        bsd = _BSD_LINE.match(line)
        if bsd and Path(bsd.group(1).strip()).name == filename:
            return bsd.group(2).lower()
    if single and len(lines) >= 1:
        only = re.fullmatch(r"([A-Fa-f0-9]{64})(\s+\S.*)?", lines[0])
        if only and (only.group(2) is None or Path(only.group(2).strip().lstrip("*")).name == filename):
            return only.group(1).lower()
    return ""


def _same_release(url: str, owner: str, repo: str, tag: str) -> bool:
    parts = urlsplit(url or "")
    prefix = f"/{owner}/{repo}/releases/download/{tag}/"
    return parts.scheme == "https" and (parts.hostname or "").lower() == "github.com" and parts.path.startswith(prefix)


def _github_asset(item: dict, fetch) -> list[dict]:
    url = item.get("download_url") or ""
    match = re.search(r"github\.com/([^/]+)/([^/]+)/releases/download/([^/]+)/([^/?#]+)", url)
    if not match:
        return []
    owner, repo, tag, filename = match.groups()
    release = fetch(f"https://api.github.com/repos/{owner}/{repo}/releases/tags/{tag}", None)
    if not isinstance(release, dict):
        return []
    assets = [asset for asset in release.get("assets") or [] if isinstance(asset, dict)]
    wanted = next((asset for asset in assets if asset.get("name") == filename), None)
    sha = ""
    source = "github"
    sums_url = ""
    if wanted:
        digest = wanted.get("digest") or ""
        if isinstance(digest, str) and digest.startswith("sha256:"):
            sha = digest.split(":", 1)[1]
    for asset in sums_candidates(assets, filename):
        link = str(asset.get("browser_download_url") or "")
        if not _same_release(link, owner, repo, tag):
            continue  # only read checksum files published in this same release
        sums_url = sums_url or link
        if sha:
            break
        try:
            body = fetch(link, None)
        except Exception:  # noqa: BLE001, S112 - a missing checksum file only means we cannot compare
            continue
        text = body.get("text") if isinstance(body, dict) else body if isinstance(body, str) else ""
        own = str(asset.get("name") or "").lower().startswith(filename.lower())
        found = parse_sums(text or "", filename, single=own)
        if found:
            sha = found
            source = "github-sums"
            sums_url = link
            break
    return [{
        "path": filename,
        "sha256": sha,
        "oid": "",
        "size": int((wanted or {}).get("size") or 0),
        "source": source,
        "sums_url": sums_url,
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
    report = {"id": item.get("id"), "name": item.get("name"), "files": rows}
    report["outcome"] = checksum_outcome(report)["status"]
    return report


# Small files a model cannot load without. Upstream often lists them with only a git blob id,
# so a missing copy would pass unnoticed. A selected one that is not on disk fails the item.
REQUIRED_SIDECARS = frozenset({
    "config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "tokenizer.model",
    "vocab.json",
    "merges.txt",
    "model_index.json",
})


def required_sidecar(path: str) -> bool:
    name = str(path or "").replace("\\", "/").rsplit("/", 1)[-1]
    if name.lower().startswith(("license", "licence")):
        return True
    return name in REQUIRED_SIDECARS


def checksum_outcome(report: dict) -> dict:
    """Classify a verify_item report.

    A digest that disagrees fails the item. So does a selected file that upstream lists with
    a digest but that is not on disk: a partial snapshot must not pass because one file matched.
    Files that only have a git blob id (small non-LFS files) fail the item only when they are a file
    the model cannot load without (config, tokenizer or license) and are not on disk. A source that
    publishes no digests at all still completes as unverified.
    """
    files = list((report or {}).get("files") or [])
    mismatches = [row for row in files if row.get("status") == "mismatch"]
    missing = [
        row for row in files
        if row.get("status") == "source_ready"
        or (row.get("status") == "unknown" and row.get("present") is False and required_sidecar(row.get("path")))
    ]
    matches = [row for row in files if row.get("status") == "match"]
    if mismatches:
        status = "mismatch"
        ok = False
    elif missing:
        status = "incomplete"
        ok = False
    elif matches:
        status = "verified"
        ok = True
    else:
        status = "unverified"
        ok = True
    return {"ok": ok, "status": status, "mismatches": mismatches, "missing": missing, "matches": matches}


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
