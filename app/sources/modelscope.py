"""ModelScope (modelscope.cn) model repos: inspect the file list, then download each file over HTTPS.

ModelScope publishes a sha256 for every file, so each one is checked as it lands. Nothing
here sends the Hugging Face token anywhere.
"""

from __future__ import annotations

import re
from urllib.parse import quote, urlparse

from app.sources.multifile import SourceError, get_json, safe_relative, selected

API = "https://modelscope.cn/api/v1/models"
HOSTS = {"modelscope.cn", "www.modelscope.cn"}
REPO_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,96}/[A-Za-z0-9][A-Za-z0-9._-]{0,160}$")


def parse(text: str) -> str | None:
    """The org/name repo id for a ModelScope URL or a modelscope:org/name id, else None."""
    raw = (text or "").strip()
    if raw.lower().startswith("modelscope:"):
        repo = raw.split(":", 1)[1].strip().strip("/")
    else:
        parsed = urlparse(raw)
        if parsed.scheme not in {"http", "https"} or (parsed.hostname or "").lower() not in HOSTS:
            return None
        parts = [part for part in (parsed.path or "").split("/") if part]
        if len(parts) < 3 or parts[0] != "models":
            raise SourceError("That ModelScope URL does not include an org and model name.")
        repo = f"{parts[1]}/{parts[2]}"
    if not REPO_ID.fullmatch(repo):
        raise SourceError("That ModelScope repo id has unexpected characters.")
    return repo


def files_url(repo: str, revision: str = "master") -> str:
    return f"{API}/{repo}/repo/files?Revision={quote(revision, safe='')}&Recursive=true"


def file_url(repo: str, path: str, revision: str = "master") -> str:
    return f"{API}/{repo}/repo?Revision={quote(revision, safe='')}&FilePath={quote(path, safe='')}"


def file_rows(repo: str, payload, revision: str = "master") -> list[dict]:
    data = payload.get("Data") if isinstance(payload, dict) else None
    rows = []
    for entry in (data or {}).get("Files") or []:
        if not isinstance(entry, dict) or entry.get("Type") != "blob" or not entry.get("Path"):
            continue
        path = safe_relative(str(entry["Path"]))
        rows.append({
            "path": path,
            "size": int(entry.get("Size") or 0),
            "sha256": str(entry.get("Sha256") or "").lower(),
            "url": file_url(repo, path, revision),
        })
    return rows


def inspect(repo: str, fetch_json) -> dict:
    info = fetch_json(f"{API}/{repo}")
    data = info.get("Data") if isinstance(info, dict) else None
    if not isinstance(data, dict) or info.get("Code") not in (None, 200):
        raise SourceError(f"ModelScope did not return the model {repo}.")
    files = file_rows(repo, fetch_json(files_url(repo)))
    total = sum(row["size"] for row in files)
    storage = int(data.get("StorageSize") or 0)
    size = total or storage
    return {
        "ok": True,
        "kind": "modelscope",
        "method": "modelscope",
        "src": repo,
        "name": str(data.get("Name") or repo.split("/")[-1]),
        "license": str(data.get("License") or "Unknown"),
        "gated": False,
        "snapshot_bytes": size,
        "gb": round(size / 1_000_000_000, 4) if size else 0,
        "estimated": not total,
        "files": [{"path": row["path"], "size": row["size"], "gguf": row["path"].lower().endswith(".gguf")} for row in files],
        "preferred_file": None,
        "page_url": f"https://modelscope.cn/models/{repo}",
        "download_url": None,
        "note": "ModelScope model",
        "warnings": [] if files else ["ModelScope listed no files for this repo."],
        "repo_type": "model",
        "source": "modelscope",
    }


def resolver(fetch_json=get_json):
    def resolve(spec):
        revision = spec.revision or "master"
        return file_rows(spec.repo_id or "", fetch_json(files_url(spec.repo_id or "", revision)), revision), {}

    return resolve


def upstream_files(item: dict, fetch) -> list[dict]:
    """Published sha256 per file, for the checksum view."""
    repo = str(item.get("src") or "")
    if not REPO_ID.fullmatch(repo):
        return []
    rows = file_rows(repo, fetch(files_url(repo, item.get("pinned_revision") or "master"), None))
    picked = selected(rows, list(item.get("include") or []), list(item.get("exclude") or []))
    return [{"path": row["path"], "sha256": row["sha256"], "oid": "", "size": row["size"], "source": "modelscope"} for row in picked]
