"""Ollama library models as a plain folder of blobs, without the Ollama daemon.

The registry manifest lists each layer by sha256 digest. Every blob lands as
blobs/sha256-<hex> and is checked against its digest. manifest.json sits beside them, so
the folder can be copied into an Ollama models directory later, offline.
"""

from __future__ import annotations

import json
import re
from urllib.parse import urlparse

from app.sources.multifile import SourceError, get_json

REGISTRY = "https://registry.ollama.ai/v2"
MANIFEST_TYPE = "application/vnd.docker.distribution.manifest.v2+json"
NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,80}$")
TAG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
DIGEST = re.compile(r"^sha256:[a-f0-9]{64}$")


def parse(text: str) -> str | None:
    """namespace/model:tag for an ollama.com URL or an ollama:name id, else None."""
    raw = (text or "").strip()
    if raw.lower().startswith("ollama:"):
        ref = raw.split(":", 1)[1].strip().strip("/")
    else:
        parsed = urlparse(raw)
        if parsed.scheme not in {"http", "https"} or (parsed.hostname or "").lower() not in {"ollama.com", "www.ollama.com"}:
            return None
        ref = (parsed.path or "").strip("/")
    parts = ref.split("/")
    if len(parts) == 1:
        parts = ["library", parts[0]]
    if len(parts) != 2:
        raise SourceError("Use an Ollama name such as llama3.2:1b or library/llama3.2:1b.")
    namespace, rest = parts
    model, _, tag = rest.partition(":")
    tag = tag or "latest"
    if not NAME.fullmatch(namespace.lower()) or not NAME.fullmatch(model.lower()) or not TAG.fullmatch(tag):
        raise SourceError("That Ollama model name has unexpected characters.")
    return f"{namespace.lower()}/{model.lower()}:{tag}"


def split(ref: str) -> tuple[str, str]:
    repo, _, tag = ref.partition(":")
    return repo, tag or "latest"


def manifest_url(ref: str) -> str:
    repo, tag = split(ref)
    return f"{REGISTRY}/{repo}/manifests/{tag}"


def blob_rows(ref: str, manifest: dict) -> list[dict]:
    if not isinstance(manifest, dict):
        raise SourceError("The Ollama registry did not return a manifest.")
    repo, _ = split(ref)
    entries = list(manifest.get("layers") or [])
    if isinstance(manifest.get("config"), dict):
        entries.append(manifest["config"])
    rows = []
    for entry in entries:
        digest = str((entry or {}).get("digest") or "")
        if not DIGEST.fullmatch(digest):
            raise SourceError(f"The manifest lists a digest the app does not accept: {digest[:30]!r}")
        hexdigest = digest.split(":", 1)[1]
        rows.append({
            "path": f"blobs/sha256-{hexdigest}",
            "size": int(entry.get("size") or 0),
            "sha256": hexdigest,
            "url": f"{REGISTRY}/{repo}/blobs/{digest}",
            "media_type": str(entry.get("mediaType") or ""),
        })
    if not rows:
        raise SourceError("The Ollama manifest lists no layers.")
    return rows


def fetch_manifest(ref: str, fetch_json=get_json) -> dict:
    return fetch_json(manifest_url(ref), {"Accept": MANIFEST_TYPE})


def inspect(ref: str, fetch_json=get_json) -> dict:
    manifest = fetch_manifest(ref, fetch_json)
    rows = blob_rows(ref, manifest)
    total = sum(row["size"] for row in rows)
    repo, tag = split(ref)
    page = f"https://ollama.com/{repo.removeprefix('library/')}:{tag}" if repo.startswith("library/") else f"https://ollama.com/{repo}:{tag}"
    return {
        "ok": True,
        "kind": "ollama",
        "method": "ollama",
        "src": ref,
        "name": f"{repo.split('/')[-1]} {tag} (Ollama)",
        "license": "See the license layer",
        "gated": False,
        "snapshot_bytes": total,
        "gb": round(total / 1_000_000_000, 4),
        "estimated": False,
        "files": [{"path": row["path"], "size": row["size"], "layer": row["media_type"].rsplit(".", 1)[-1]} for row in rows],
        "preferred_file": None,
        "page_url": page,
        "download_url": None,
        "note": "Ollama model blobs and manifest. No Ollama install is needed to archive it.",
        "warnings": [],
        "repo_type": "model",
        "source": "ollama",
    }


def resolver(fetch_json=get_json):
    def resolve(spec):
        ref = spec.repo_id or ""
        manifest = fetch_manifest(ref, fetch_json)
        return blob_rows(ref, manifest), {"manifest.json": json.dumps(manifest, indent=2, sort_keys=True)}

    return resolve


def upstream_files(item: dict, fetch) -> list[dict]:
    """The blob names are their digests, so the registry manifest gives every checksum."""
    try:
        ref = parse("ollama:" + str(item.get("src") or ""))
        rows = blob_rows(ref or "", fetch(manifest_url(ref or ""), None))
    except (SourceError, ValueError, TypeError):
        return []
    return [{"path": row["path"], "sha256": row["sha256"], "oid": "", "size": row["size"], "source": "ollama"} for row in rows]
