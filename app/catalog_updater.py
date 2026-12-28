"""Look for newer catalog rows and newly published upstream models."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from urllib.request import Request, urlopen

logger = logging.getLogger("archive.updates")

DEFAULT_FEED = "https://raw.githubusercontent.com/jsouth489/ai-archive-downloader/main/data/catalog.json"
HF_AUTHORS = ["Qwen", "deepseek-ai", "meta-llama", "mistralai", "black-forest-labs", "moonshotai", "google", "nvidia", "zai-org"]
GH_REPOS = ["ggml-org/llama.cpp", "ollama/ollama", "vllm-project/vllm", "Comfy-Org/ComfyUI"]
HF_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
HF_URL = re.compile(r"^https://(?:huggingface\.co|hf\.co)/(?:datasets/|spaces/)?([^/\s]+/[^/\s?#]+)", re.I)
SKIP_ASSET = re.compile(r"(sha256|checksum|sums|\.sig$|\.asc$|\.txt$|\.json$)", re.I)
PREFER_ASSET = (".zip", ".tar.gz", ".tgz", ".exe", ".msi", ".dmg", ".appimage", ".whl", ".vsix")


def default_fetch(url: str):
    request = Request(url, headers={"User-Agent": "offline-ai-archive/1.0", "Accept": "application/vnd.github+json"})  # noqa: S310 - fixed https URLs
    with urlopen(request, timeout=30) as response:  # noqa: S310  # nosec B310
        return json.loads(response.read().decode())


class CatalogUpdater:
    def __init__(self, fetch=None, feed_url: str = DEFAULT_FEED):
        self.fetch = fetch or default_fetch
        self.feed_url = feed_url
        self.last = {"checked": False, "checked_at": "", "feed_new": [], "upstream_new": [], "error": ""}

    def status(self) -> dict:
        return {
            "checked": self.last.get("checked", False),
            "checked_at": self.last.get("checked_at") or "",
            "feed_url": self.feed_url,
            "feed_count": len(self.last.get("feed_new") or []),
            "upstream_count": len(self.last.get("upstream_new") or []),
            "error": self.last.get("error") or "",
            "feed_new": self.last.get("feed_new") or [],
            "upstream_new": self.last.get("upstream_new") or [],
        }

    def check(self, items: list[dict]) -> dict:
        known_src = {(item.get("src") or "").lower() for item in items}
        known_names = {(item.get("name") or "").lower() for item in items}
        known_hf = {hf_repo_id(item).lower() for item in items if hf_repo_id(item)}
        feed_new = []
        upstream_new = []
        error = ""
        try:
            remote = self.fetch(self.feed_url)
            remote_items = remote.get("items") if isinstance(remote, dict) else []
            for item in remote_items or []:
                src = (item.get("src") or "").lower()
                name = (item.get("name") or "").lower()
                if src and src not in known_src and name not in known_names:
                    feed_new.append(_summary(item, "feed"))
        except Exception as exc:  # noqa: BLE001
            error = f"Catalog feed: {exc.__class__.__name__}"
        for author in HF_AUTHORS:
            try:
                rows = self.fetch(f"https://huggingface.co/api/models?author={author}&sort=lastModified&limit=5&full=false")
            except Exception as exc:  # noqa: BLE001
                logger.info("catalog update lookup failed: %s", exc)
                continue
            if not isinstance(rows, list):
                continue
            for row in rows:
                repo = row.get("id") or row.get("modelId") or ""
                if repo and repo.lower() not in known_hf:
                    upstream_new.append({
                        "name": repo.split("/")[-1],
                        "src": repo,
                        "kind": "hf",
                        "method": "hf_snapshot",
                        "maker": author,
                        "origin": "huggingface",
                        "note": "Newly listed on Hugging Face.",
                    })
        for repo in GH_REPOS:
            try:
                release = self.fetch(f"https://api.github.com/repos/{repo}/releases/latest")
            except Exception as exc:  # noqa: BLE001
                logger.info("catalog update lookup failed: %s", exc)
                continue
            if not isinstance(release, dict):
                continue
            tag = release.get("tag_name") or ""
            key = f"https://github.com/{repo}/releases/tag/{tag}".lower()
            if tag and key not in known_src and tag.lower() not in known_names:
                upstream_new.append({
                    "name": f"{repo.split('/')[-1]} {tag}",
                    "src": f"https://github.com/{repo}/releases/tag/{tag}",
                    "kind": "web",
                    "method": "http",
                    "maker": repo.split("/")[0],
                    "origin": "github",
                    "note": f"Newer GitHub release {tag}.",
                    "download_url": (pick_release_asset(release.get("assets") or [], repo=repo) or {}).get("browser_download_url"),
                })
        checked_at = datetime.now(UTC).replace(microsecond=0).isoformat()
        self.last = {"checked": True, "checked_at": checked_at, "feed_new": feed_new, "upstream_new": upstream_new, "error": error}
        return self.status()


def hf_repo_id(item: dict) -> str:
    """The Hugging Face org/name for a catalog row, or empty when the row is not a HF repo."""
    src = str((item or {}).get("src") or "").strip()
    match = HF_URL.match(src)
    if match:
        return match.group(1)
    if (item or {}).get("kind") == "hf" and HF_REPO.fullmatch(src):
        return src
    if HF_REPO.fullmatch(src) and (item or {}).get("method", "").startswith("hf"):
        return src
    return src if (item or {}).get("kind") == "hf" and HF_REPO.fullmatch(src) else ""


def pick_release_asset(assets: list, repo: str = "") -> dict:
    """Pick a downloadable release file by name, skipping checksums and notes."""
    rows = [row for row in assets or [] if isinstance(row, dict) and row.get("browser_download_url")]
    usable = [row for row in rows if not SKIP_ASSET.search(str(row.get("name") or ""))]
    pool = usable or rows
    for suffix in PREFER_ASSET:
        for row in pool:
            if str(row.get("name") or "").lower().endswith(suffix):
                return row
    return pool[0] if pool else {}


def _summary(item: dict, origin: str) -> dict:
    return {
        "name": item.get("name"),
        "src": item.get("src"),
        "kind": item.get("kind"),
        "method": item.get("method"),
        "maker": item.get("maker"),
        "category": item.get("category"),
        "section": item.get("section"),
        "gb": item.get("gb"),
        "license": item.get("license"),
        "note": item.get("note") or "Added from the catalog feed.",
        "origin": origin,
        "suite": item.get("suite") or 1,
        "tier": item.get("tier") or "opt",
        "download_url": item.get("download_url"),
    }
