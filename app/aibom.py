"""AI bill of materials for the archive, in CycloneDX 1.6 JSON (an ML-BOM).

The BOM lists every archived model, dataset, tool and package with its source, revision,
license, package URL and the SHA-256 of each file, so an auditor can see exactly what the
archive holds and where each part came from. Export writes AI-BOM.cdx.json to the archive
root and signs it with the same Ed25519 key as the manifest (AI-BOM.cdx.json.sig).

File digests come from ARCHIVE-MANIFEST.json when it is there, so the BOM does not hash
the archive a second time. Check a copied BOM offline with only the public key:

    python -m app.aibom verify /path/to/archive [trusted data folder]
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from app import __version__
from app.manifest import MANIFEST_NAME, _files_for, _tracked
from app.paths import join_path
from app.risk import item_risk, license_kind
from app.util import read_json

BOM_NAME = "AI-BOM.cdx.json"
BOM_SIG = "AI-BOM.cdx.json.sig"
SPEC_VERSION = "1.6"
SIG_FORMAT = "offline-ai-archive-file-signature-v1"

SPDX_IDS = {
    "apache 2.0": "Apache-2.0",
    "apache-2.0": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "mit": "MIT",
    "bsd-3-clause": "BSD-3-Clause",
    "bsd 3-clause": "BSD-3-Clause",
    "bsd-2-clause": "BSD-2-Clause",
    "gpl-3.0": "GPL-3.0-only",
    "agpl-3.0": "AGPL-3.0-only",
    "lgpl-3.0": "LGPL-3.0-only",
    "mpl-2.0": "MPL-2.0",
    "cc-by-4.0": "CC-BY-4.0",
    "cc by 4.0": "CC-BY-4.0",
    "cc-by-sa-4.0": "CC-BY-SA-4.0",
    "cc0-1.0": "CC0-1.0",
    "cc0": "CC0-1.0",
    "unlicense": "Unlicense",
}
MODEL_CATEGORIES = {"open_weight_model", "encoders_vaes"}


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def component_type(item: dict) -> str:
    method = item.get("method") or ""
    category = item.get("category") or ""
    if category == "knowledge_datasets":
        return "data"
    if method in {"hf_snapshot", "hf_files"} and (category in MODEL_CATEGORIES or category in {"", "custom"}):
        return "machine-learning-model"
    if method == "pip":
        return "library"
    if method == "docker":
        return "container"
    if method in {"hf_snapshot", "hf_files"}:
        return "data" if category == "config_files" else "machine-learning-model"
    return "application"


def purl(item: dict, revision: str) -> str:
    method = item.get("method") or ""
    src = str(item.get("src") or "").strip()
    version = f"@{quote(revision, safe='')}" if revision else ""
    if method in {"hf_snapshot", "hf_files"} and "/" in src and not src.startswith("http"):
        org, name = src.split("/", 1)
        return f"pkg:huggingface/{quote(org, safe='')}/{quote(name, safe='')}{version}"
    if method == "git":
        lowered = src.lower().removesuffix(".git")
        for prefix in ("https://github.com/", "http://github.com/", "github.com/"):
            if lowered.startswith(prefix):
                path = src[len(prefix):].removesuffix(".git").strip("/")
                parts = path.split("/")
                if len(parts) >= 2:
                    return f"pkg:github/{quote(parts[0], safe='')}/{quote(parts[1], safe='')}{version}"
    if method == "docker" and item.get("docker_image"):
        image = str(item["docker_image"]).split("@")[0]
        name = image.rsplit(":", 1)[0] if ":" in image.split("/")[-1] else image
        tag = image.rsplit(":", 1)[1] if ":" in image.split("/")[-1] else ""
        ref = f"@{quote(revision, safe='')}" if revision.startswith("sha256:") else (f"@{quote(tag, safe='')}" if tag else "")
        return f"pkg:docker/{quote(name, safe='/')}{ref}"
    if method == "pip" and item.get("packages"):
        first = str((item.get("packages") or [""])[0])
        name, _, ver = first.partition("==")
        return f"pkg:pypi/{quote(name.strip().lower(), safe='')}" + (f"@{quote(ver.strip(), safe='')}" if ver else "")
    name = quote(str(item.get("leaf") or item.get("id") or "item"), safe="")
    url = item.get("download_url") or (src if src.startswith("http") else "")
    query = f"?download_url={quote(str(url), safe='')}" if url else ""
    return f"pkg:generic/{name}{version}{query}"


def licenses(text: str) -> list[dict]:
    text = (text or "").strip()
    if not text or text.lower() in {"unknown", "n/a"}:
        return []
    spdx = SPDX_IDS.get(text.lower())
    if spdx:
        return [{"license": {"id": spdx}}]
    return [{"license": {"name": text}}]


def _external(item: dict) -> list[dict]:
    refs = []
    src = str(item.get("src") or "")
    method = item.get("method") or ""
    if method in {"hf_snapshot", "hf_files"} and "/" in src and not src.startswith("http"):
        refs.append({"type": "distribution", "url": f"https://huggingface.co/{src}"})
    elif src.startswith(("http://", "https://")):
        refs.append({"type": "vcs" if method == "git" else "distribution", "url": src})
    if item.get("download_url") and item.get("download_url") != src:
        refs.append({"type": "distribution", "url": str(item["download_url"])})
    if item.get("page_url"):
        refs.append({"type": "website", "url": str(item["page_url"])})
    return refs


def _manifest_files(base_dir: str) -> dict[str, list[dict]]:
    data = read_json(Path(join_path(base_dir, MANIFEST_NAME))) or {}
    found = {}
    for row in data.get("items") or []:
        if isinstance(row, dict) and row.get("id"):
            found[str(row["id"])] = [entry for entry in row.get("files") or [] if isinstance(entry, dict)]
    return found


def build_bom(base_dir: str, items: list[dict], records: dict, compute_missing: bool = True) -> dict:
    """Build the CycloneDX document. Files come from the manifest, else they are hashed now."""
    from_manifest = _manifest_files(base_dir)
    base = Path(base_dir)
    components = []
    dependencies = []
    root_ref = "archive"
    for item in items:
        record = records.get(item["id"]) or {}
        if not _tracked(item, record):
            continue
        pinned = (record.get("pinned_revision") or item.get("pinned_revision") or "").strip()
        resolved = (record.get("resolved_revision") or "").strip()
        revision = pinned or resolved
        files = from_manifest.get(item["id"])
        if files is None:
            files = _files_for(base, item.get("relpath") or "") if compute_missing else []
        risk = item_risk(item, record)
        ref = f"item:{item['id']}"
        properties = [
            {"name": "offline-ai-archive:catalog-id", "value": item["id"]},
            {"name": "offline-ai-archive:method", "value": str(item.get("method") or "")},
            {"name": "offline-ai-archive:category", "value": str(item.get("category") or "")},
            {"name": "offline-ai-archive:suite", "value": str(item.get("suite") or "")},
            {"name": "offline-ai-archive:tier", "value": str(item.get("tier") or "")},
            {"name": "offline-ai-archive:gated", "value": "true" if item.get("gated") else "false"},
            {"name": "offline-ai-archive:license-kind", "value": license_kind(item.get("license") or "")},
            {"name": "offline-ai-archive:relpath", "value": str(item.get("relpath") or "")},
            {"name": "offline-ai-archive:checksum-status", "value": str(record.get("checksum_status") or "")},
            {"name": "offline-ai-archive:second-opinion", "value": str(record.get("second_opinion") or "")},
            {"name": "offline-ai-archive:pickle-files", "value": "unknown" if risk["pickle"] is None else str(bool(risk["pickle"])).lower()},
            {"name": "offline-ai-archive:pickle-scan", "value": str(record.get("pickle_scan") or "")},
        ]
        if item.get("pack_id"):
            properties.append({"name": "offline-ai-archive:pack", "value": str(item["pack_id"])})
        if pinned:
            properties.append({"name": "offline-ai-archive:pinned-revision", "value": pinned})
        component = {
            "type": component_type(item),
            "bom-ref": ref,
            "name": str(item.get("name") or item["id"]),
            "version": revision or "unversioned",
            "purl": purl(item, revision),
            "licenses": licenses(item.get("license") or ""),
            "externalReferences": _external(item),
            "properties": properties,
        }
        if item.get("maker"):
            component["supplier"] = {"name": str(item["maker"])}
        if item.get("note"):
            component["description"] = str(item["note"])[:500]
        if files:
            component["components"] = [
                {
                    "type": "file",
                    "bom-ref": f"{ref}:file:{entry.get('path')}",
                    "name": str(entry.get("path") or ""),
                    "hashes": [{"alg": "SHA-256", "content": str(entry.get("sha256") or "")}] if entry.get("sha256") else [],
                    "properties": [{"name": "offline-ai-archive:size", "value": str(int(entry.get("size") or 0))}],
                }
                for entry in files
            ]
        if not component["licenses"]:
            component.pop("licenses")
        components.append(component)
        dependencies.append(ref)
    return {
        "bomFormat": "CycloneDX",
        "specVersion": SPEC_VERSION,
        "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "metadata": {
            "timestamp": _now(),
            "tools": {"components": [{"type": "application", "name": "Offline AI Archive", "version": __version__}]},
            "component": {
                "type": "data",
                "bom-ref": root_ref,
                "name": "Offline AI Archive",
                "description": "An offline archive of AI models, datasets and tools.",
            },
            "properties": [{"name": "offline-ai-archive:component-count", "value": str(len(components))}],
        },
        "components": components,
        "dependencies": [{"ref": root_ref, "dependsOn": dependencies}],
    }


# Detached signatures for one file, shared with the attestations.


def _file_message(name: str, digest: str, key: str) -> bytes:
    body = {"format": SIG_FORMAT, "file": name, "sha256": digest, "key_id": key}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_file(path: Path, data_dir: str | os.PathLike) -> dict:
    from app.signing import ARCHIVE_PUB, ensure_key  # noqa: PLC0415

    key = ensure_key(data_dir)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    signature = key["private"].sign(_file_message(path.name, digest, key["key_id"]))
    body = {
        "format": SIG_FORMAT,
        "file": path.name,
        "sha256": digest,
        "key_id": key["key_id"],
        "algorithm": "ed25519",
        "signature": base64.b64encode(signature).decode("ascii"),
    }
    sig_path = path.with_name(path.name + ".sig")
    sig_path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    pub = path.parent / ARCHIVE_PUB
    if not pub.is_file() or pub.read_bytes() != key["public_pem"]:
        pub.write_bytes(key["public_pem"])
    return {"status": "signed", "key_id": key["key_id"], "signature_file": sig_path.name}


def verify_file(path: Path, data_dir: str | os.PathLike | None = None, public_pem: bytes | None = None) -> dict:
    """valid: this computer's key. valid_untrusted: only the key stored in the archive. invalid: changed."""
    from app.signing import ARCHIVE_PUB, PUB_NAME, SigningUnavailable, _crypto, key_id  # noqa: PLC0415

    sig_path = path.with_name(path.name + ".sig")
    if not path.is_file():
        return {"status": "missing", "message": f"{path.name} is not in the archive folder. Export it first."}
    if not sig_path.is_file():
        return {"status": "unsigned", "message": f"{path.name} is not signed. Export it again to sign it."}
    try:
        serialization, _, _ = _crypto()
    except SigningUnavailable as exc:
        return {"status": "unavailable", "message": str(exc)}
    try:
        body = json.loads(sig_path.read_text(encoding="utf-8"))
        signature = base64.b64decode(str(body.get("signature") or ""), validate=True)
    except (OSError, ValueError) as exc:
        return {"status": "invalid", "message": f"The signature file could not be read: {exc}"}
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != body.get("sha256"):
        return {"status": "invalid", "key_id": body.get("key_id"), "message": f"{path.name} changed after it was signed."}
    message = _file_message(path.name, digest, str(body.get("key_id") or ""))
    candidates = []
    if public_pem:
        candidates.append(("valid", public_pem))
    trusted = Path(data_dir) / "signing" / PUB_NAME if data_dir else None
    if trusted and trusted.is_file():
        candidates.append(("valid", trusted.read_bytes()))
    shipped = path.parent / ARCHIVE_PUB
    if shipped.is_file() and not public_pem:  # a key the caller trusts is never swapped for the archive's own copy
        candidates.append(("valid_untrusted", shipped.read_bytes()))
    if not candidates:
        return {"status": "invalid", "key_id": body.get("key_id"), "message": "No public key was found to check the signature."}
    for status, pem in candidates:
        try:
            serialization.load_pem_public_key(pem).verify(signature, message)
        except Exception:  # noqa: BLE001, S112 - try the next key
            continue
        found = key_id(pem)
        text = "Signed by this computer's key."
        if status != "valid":
            text = f"Signed by the key stored in the archive ({found}). Compare it with a key ID you trust."
        return {"status": status, "key_id": found, "message": text}
    return {"status": "invalid", "key_id": body.get("key_id"), "message": "The signature does not match the public key."}


def export_bom(base_dir: str, items: list[dict], records: dict, data_dir: str | os.PathLike, compute_missing: bool = True) -> dict:
    bom = build_bom(base_dir, items, records, compute_missing=compute_missing)
    base = Path(base_dir)
    base.mkdir(parents=True, exist_ok=True)
    path = base / BOM_NAME
    path.write_text(json.dumps(bom, indent=2) + "\n", encoding="utf-8")
    try:
        signed = sign_file(path, data_dir)
    except Exception as exc:  # noqa: BLE001 - the BOM is still useful unsigned
        signed = {"status": "unsigned", "message": str(exc)}
    file_count = sum(len(component.get("components") or []) for component in bom["components"])
    return {
        "path": BOM_NAME,
        "serial": bom["serialNumber"],
        "created_at": bom["metadata"]["timestamp"],
        "component_count": len(bom["components"]),
        "file_count": file_count,
        "signature": signed,
    }


def verify_bom(base_dir: str, data_dir: str | os.PathLike | None = None, public_pem: bytes | None = None) -> dict:
    path = Path(join_path(base_dir, BOM_NAME))
    result = verify_file(path, data_dir, public_pem)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            result["component_count"] = len(data.get("components") or [])
            result["spec_version"] = data.get("specVersion")
        except ValueError:
            result["status"] = "invalid"
            result["message"] = "AI-BOM.cdx.json is not valid JSON."
    return result


def bom_status(base_dir: str) -> dict:
    path = Path(join_path(base_dir, BOM_NAME))
    if not path.is_file():
        return {"exists": False}
    data = read_json(path) or {}
    return {
        "exists": True,
        "path": BOM_NAME,
        "created_at": (data.get("metadata") or {}).get("timestamp"),
        "serial": data.get("serialNumber"),
        "component_count": len(data.get("components") or []),
        "signed": path.with_name(BOM_SIG).is_file(),
    }


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 2 or args[0] != "verify":
        print("usage: python -m app.aibom verify <archive folder> [trusted data folder | public key .pem]")
        return 2
    extra = args[2] if len(args) > 2 else None
    if extra and not Path(extra).exists():
        print(f"{extra} was not found. Give a trusted data folder or a public key .pem file.")
        return 2
    pem = Path(extra).read_bytes() if extra and Path(extra).is_file() else None
    data_dir = extra if extra and Path(extra).is_dir() else None
    result = verify_bom(args[1], data_dir, pem)
    print(json.dumps(result, indent=2))
    # With a trusted key named, only that key counts as a pass.
    passing = {"valid"} if extra else {"valid", "valid_untrusted"}
    return 0 if result["status"] in passing else 1


if __name__ == "__main__":
    raise SystemExit(main())
