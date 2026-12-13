"""Civitai model and version pages: inspect the version's files and their published SHA256.

A Civitai file is saved as a plain http item with source "civitai" and the published
sha256, so the normal HTTP path downloads it and the normal checksum check verifies it.
A Civitai token, if one is set, has its own slot and is only ever sent to civitai.com.
"""

from __future__ import annotations

import contextlib
import re
from urllib.parse import parse_qs, urlparse

from app.sources.multifile import SourceError

API = "https://civitai.com/api/v1"
HOSTS = {"civitai.com", "www.civitai.com"}
DOWNLOAD = re.compile(r"^https://civitai\.com/api/download/models/\d{1,12}(\?[A-Za-z0-9=&_.%-]{0,200})?$")
SHA256 = re.compile(r"^[A-Fa-f0-9]{64}$")


def parse(text: str) -> tuple[str, str] | None:
    """(model_id, version_id) for a Civitai URL or civitai:<model id>, else None. Either may be ""."""
    raw = (text or "").strip()
    if raw.lower().startswith("civitai:"):
        value = raw.split(":", 1)[1].strip()
        model, _, version = value.partition("@")
        if not model.isdigit() or (version and not version.isdigit()):
            raise SourceError("Use civitai:<model id>, or civitai:<model id>@<version id>.")
        return model, version
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or (parsed.hostname or "").lower() not in HOSTS:
        return None
    parts = [part for part in (parsed.path or "").split("/") if part]
    query = parse_qs(parsed.query or "")
    if len(parts) >= 4 and parts[:3] == ["api", "download", "models"] and parts[3].isdigit():
        return "", parts[3]
    if len(parts) >= 2 and parts[0] == "models" and parts[1].isdigit():
        version = (query.get("modelVersionId") or [""])[0]
        if version and not version.isdigit():
            raise SourceError("That Civitai modelVersionId is not a number.")
        return parts[1], version
    raise SourceError("Paste a Civitai model page such as civitai.com/models/12345.")


def page_url(model: str, version: str) -> str:
    base = f"https://civitai.com/models/{model}" if model else "https://civitai.com/models"
    return base + (f"?modelVersionId={version}" if version and model else "")


def _license(model: dict) -> str:
    commercial = model.get("allowCommercialUse")
    if isinstance(commercial, list):
        commercial = ", ".join(str(part) for part in commercial) or "None"
    derivatives = model.get("allowDerivatives")
    parts = ["Civitai model terms"]
    if commercial not in (None, ""):
        parts.append(f"commercial use: {commercial}")
    if derivatives is not None:
        parts.append("derivatives allowed" if derivatives else "no derivatives")
    return ", ".join(parts)


def file_rows(version: dict) -> list[dict]:
    rows = []
    for entry in version.get("files") or []:
        if not isinstance(entry, dict):
            continue
        url = str(entry.get("downloadUrl") or "")
        if not DOWNLOAD.fullmatch(url):
            continue  # only civitai.com's own download endpoint, never a link to another host
        name = str(entry.get("name") or "").strip()
        if not name or "/" in name or "\\" in name or name in {".", ".."}:
            continue
        sha = str((entry.get("hashes") or {}).get("SHA256") or "")
        rows.append({
            "path": name,
            "size": int(float(entry.get("sizeKB") or 0) * 1024),
            "sha256": sha.lower() if SHA256.fullmatch(sha) else "",
            "url": url,
            "primary": bool(entry.get("primary")),
            "file_type": str(entry.get("type") or ""),
            "gguf": name.lower().endswith(".gguf"),
        })
    return rows


def inspect(model_id: str, version_id: str, fetch_json) -> dict:
    if version_id:
        version = fetch_json(f"{API}/model-versions/{version_id}")
        model_id = model_id or str(version.get("modelId") or "")
        model = dict(version.get("model") or {})
        if model_id.isdigit() and not model.get("allowCommercialUse"):
            with contextlib.suppress(Exception):  # the version alone still has the files
                model = {**fetch_json(f"{API}/models/{model_id}"), **model}
    else:
        model = fetch_json(f"{API}/models/{model_id}")
        versions = [entry for entry in model.get("modelVersions") or [] if isinstance(entry, dict)]
        if not versions:
            raise SourceError("That Civitai model has no published versions.")
        version = versions[0]
        version_id = str(version.get("id") or "")
    if not isinstance(version, dict):
        raise SourceError("Civitai did not return that model version.")
    rows = file_rows(version)
    if not rows:
        raise SourceError("Civitai listed no downloadable files for that version.")
    primary = next((row for row in rows if row["primary"]), rows[0])
    warnings = []
    if model.get("nsfw"):
        warnings.append("Civitai marks this model as adult content.")
    if model.get("poi"):
        warnings.append("Civitai marks this model as depicting a real person. Check the terms before keeping it.")
    if not primary["sha256"]:
        warnings.append("Civitai published no SHA256 for this file, so it cannot be checked after download.")
    name = " ".join(part for part in (str(model.get("name") or "").strip(), str(version.get("name") or "").strip()) if part)
    return {
        "ok": True,
        "kind": "civitai",
        "method": "http",
        "source": "civitai",
        "src": primary["url"],
        "name": name or f"Civitai model {model_id}",
        "license": _license(model),
        "gated": False,
        "snapshot_bytes": primary["size"],
        "gb": round(primary["size"] / 1_000_000_000, 4),
        "estimated": False,
        "files": rows,
        "preferred_file": primary["path"],
        "page_url": page_url(model_id, version_id),
        "download_url": primary["url"],
        "sha256": primary["sha256"],
        "file_name": primary["path"],
        "note": " ".join(part for part in ("Civitai", str(model.get("type") or ""), str(version.get("baseModel") or "")) if part),
        "warnings": warnings,
        "repo_type": "model",
    }


def upstream_files(item: dict) -> list[dict]:
    """The sha256 Civitai published, saved on the item when it was added."""
    sha = str(item.get("sha256") or "")
    if not SHA256.fullmatch(sha):
        return []
    name = str(item.get("relpath") or "").replace("\\", "/").rsplit("/", 1)[-1]
    return [{"path": name, "sha256": sha.lower(), "oid": "", "size": int(item.get("size_bytes_est") or 0), "source": "civitai"}]
