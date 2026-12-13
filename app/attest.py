"""Signed provenance attestations for each archived item.

Each attestation is an in-toto Statement v1. Its subject is the item's files with their
SHA-256 digests, and its predicate records where the files came from, which revision,
when they arrived and which checks they passed (upstream checksums, the hf cache verify
second opinion, the pickle scan and any policy rule). The statement is wrapped in a DSSE
envelope and signed with the archive's Ed25519 key, so it can travel across an air gap
and be checked on the far side:

    python -m app.attest verify /path/to/archive [trusted data folder | public key .pem]

Files go to ATTESTATIONS/<item id>.intoto.jsonl in the archive root, one envelope per line.
"""

from __future__ import annotations

import base64
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from app import __version__
from app.aibom import _manifest_files
from app.manifest import _files_for, _hash_file, _tracked
from app.paths import join_path, sanitize_segment
from app.util import atomic_write_json, read_json

ATTEST_DIR = "ATTESTATIONS"
INDEX_NAME = "INDEX.json"
PAYLOAD_TYPE = "application/vnd.in-toto+json"
STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
PREDICATE_TYPE = "https://offline-ai-archive.dev/provenance/v1"


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def pae(payload_type: str, payload: bytes) -> bytes:
    """DSSE pre-authentication encoding: DSSEv1 SP len(type) SP type SP len(body) SP body."""
    kind = payload_type.encode("utf-8")
    return b"DSSEv1 " + str(len(kind)).encode() + b" " + kind + b" " + str(len(payload)).encode() + b" " + payload


def statement(item: dict, record: dict, files: list[dict], policy: dict | None = None) -> dict:
    pinned = (record.get("pinned_revision") or item.get("pinned_revision") or "").strip()
    resolved = (record.get("resolved_revision") or "").strip()
    subject = [
        {"name": str(entry.get("path") or ""), "digest": {"sha256": str(entry.get("sha256") or "")}}
        for entry in files
        if entry.get("sha256")
    ]
    checks = {
        "upstream_checksums": str(record.get("checksum_status") or "not_run"),
        "second_opinion": str(record.get("second_opinion") or "not_run"),
        "pickle_scan": str(record.get("pickle_scan") or "not_run"),
    }
    predicate = {
        "builder": {"id": "offline-ai-archive", "version": __version__},
        "item": {
            "id": item["id"],
            "name": item.get("name") or item["id"],
            "method": item.get("method") or "",
            "category": item.get("category") or "",
            "license": item.get("license") or "",
            "gated": bool(item.get("gated")),
            "relpath": item.get("relpath") or "",
        },
        "source": {
            "uri": str(item.get("src") or item.get("download_url") or ""),
            "download_url": str(item.get("download_url") or ""),
            "revision": pinned or resolved,
            "pinned": bool(pinned),
        },
        "downloaded_at": str(record.get("completed_at") or record.get("finished_at") or record.get("updated_at") or ""),
        "checks": checks,
        "attested_at": _now(),
    }
    if policy:
        predicate["policy"] = policy
    elif record.get("policy"):
        predicate["policy"] = record["policy"]
    return {"_type": STATEMENT_TYPE, "subject": subject, "predicateType": PREDICATE_TYPE, "predicate": predicate}


def sign_envelope(body: dict, private_key, key_id: str) -> dict:
    payload = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signature = private_key.sign(pae(PAYLOAD_TYPE, payload))
    return {
        "payloadType": PAYLOAD_TYPE,
        "payload": base64.b64encode(payload).decode("ascii"),
        "signatures": [{"keyid": key_id, "sig": base64.b64encode(signature).decode("ascii")}],
    }


def open_envelope(envelope: dict, public_keys: list[tuple[str, bytes]]) -> tuple[str, dict | None, str]:
    """Return (status, statement, key id). Status is valid, valid_untrusted or invalid."""
    from app.signing import _crypto, key_id  # noqa: PLC0415

    serialization, _, _ = _crypto()
    try:
        if envelope.get("payloadType") != PAYLOAD_TYPE:
            return "invalid", None, ""
        payload = base64.b64decode(str(envelope.get("payload") or ""), validate=True)
        signatures = [
            base64.b64decode(str(row.get("sig") or ""), validate=True) for row in envelope.get("signatures") or [] if isinstance(row, dict)
        ]
    except (ValueError, AttributeError):
        return "invalid", None, ""
    message = pae(PAYLOAD_TYPE, payload)
    for status, pem in public_keys:
        try:
            public = serialization.load_pem_public_key(pem)
        except ValueError:
            continue
        for signature in signatures:
            try:
                public.verify(signature, message)
            except Exception:  # noqa: BLE001, S112 - try the next signature
                continue
            try:
                body = json.loads(payload.decode("utf-8"))
            except ValueError:
                return "invalid", None, ""
            return status, body, key_id(pem)
    return "invalid", None, ""


def _file_name(item_id: str) -> str:
    return sanitize_segment(item_id, "item") + ".intoto.jsonl"


def export_attestations(base_dir: str, items: list[dict], records: dict, data_dir: str | os.PathLike, policy: dict | None = None) -> dict:
    """Write one signed attestation per archived item that has files."""
    from app.signing import ARCHIVE_PUB, ensure_key  # noqa: PLC0415

    key = ensure_key(data_dir)
    base = Path(base_dir)
    folder = Path(join_path(base_dir, ATTEST_DIR))
    folder.mkdir(parents=True, exist_ok=True)
    from_manifest = _manifest_files(base_dir)
    written = []
    skipped = []
    for item in items:
        record = records.get(item["id"]) or {}
        if not _tracked(item, record):
            continue
        files = from_manifest.get(item["id"])
        if files is None:
            files = _files_for(base, item.get("relpath") or "")
        body = statement(item, record, files, policy)
        if not body["subject"]:
            skipped.append(item["id"])
            continue
        envelope = sign_envelope(body, key["private"], key["key_id"])
        name = _file_name(item["id"])
        (folder / name).write_text(json.dumps(envelope, separators=(",", ":")) + "\n", encoding="utf-8")
        written.append({"id": item["id"], "file": f"{ATTEST_DIR}/{name}", "subjects": len(body["subject"])})
    atomic_write_json(folder / INDEX_NAME, {"format": "offline-ai-archive-attestations-v1", "created_at": _now(), "key_id": key["key_id"], "items": written})
    pub = base / ARCHIVE_PUB
    if not pub.is_file() or pub.read_bytes() != key["public_pem"]:
        pub.write_bytes(key["public_pem"])
    return {"folder": ATTEST_DIR, "written": len(written), "skipped": skipped, "key_id": key["key_id"], "items": written}


def _keys(base_dir: str, data_dir: str | os.PathLike | None, public_pem: bytes | None) -> list[tuple[str, bytes]]:
    from app.signing import ARCHIVE_PUB, PUB_NAME  # noqa: PLC0415

    keys = []
    if public_pem:
        keys.append(("valid", public_pem))
    trusted = Path(data_dir) / "signing" / PUB_NAME if data_dir else None
    if trusted and trusted.is_file():
        keys.append(("valid", trusted.read_bytes()))
    shipped = Path(join_path(base_dir, ARCHIVE_PUB))
    if shipped.is_file() and not public_pem:  # a key the caller trusts is never swapped for the archive's own copy
        keys.append(("valid_untrusted", shipped.read_bytes()))
    return keys


def verify_attestations(base_dir: str, data_dir: str | os.PathLike | None = None, public_pem: bytes | None = None, check_files: bool = False) -> dict:
    """Check every envelope's signature. Subject digests are compared with the manifest, and
    with the files on disk when check_files is set (that hashes them)."""
    from app.signing import SigningUnavailable  # noqa: PLC0415

    folder = Path(join_path(base_dir, ATTEST_DIR))
    if not folder.is_dir():
        return {"status": "missing", "ok": False, "message": "There are no attestations yet. Export them first.", "items": []}
    keys = _keys(base_dir, data_dir, public_pem)
    if not keys:
        return {"status": "invalid", "ok": False, "message": "No public key was found to check the attestations.", "items": []}
    manifest = _manifest_files(base_dir)
    rows = []
    worst = "valid"
    for path in sorted(folder.glob("*.intoto.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                envelope = json.loads(line)
                status, body, found_key = open_envelope(envelope, keys)
            except SigningUnavailable as exc:
                return {"status": "unavailable", "ok": False, "message": str(exc), "items": []}
            except ValueError:
                status, body, found_key = "invalid", None, ""
            row = {"file": f"{ATTEST_DIR}/{path.name}", "status": status, "key_id": found_key}
            if body is not None:
                predicate = body.get("predicate") or {}
                item_id = str((predicate.get("item") or {}).get("id") or "")
                row["id"] = item_id
                row["subjects"] = len(body.get("subject") or [])
                problems = _subject_problems(base_dir, body, manifest.get(item_id), check_files)
                if problems:
                    row["status"] = "mismatch"
                    row["problems"] = problems[:20]
            rows.append(row)
            worst = _worse(worst, row["status"])
    if not rows:
        return {"status": "missing", "ok": False, "message": "The attestations folder is empty. Export them first.", "items": []}
    messages = {
        "valid": "Every attestation is signed by this computer's key and matches the archive.",
        "valid_untrusted": "Every attestation is signed by the key stored in the archive. Compare its key ID with one you trust.",
        "mismatch": "Some files no longer match what was attested.",
        "invalid": "Some attestations are not signed by a trusted key or were changed.",
    }
    return {"status": worst, "ok": worst in {"valid", "valid_untrusted"}, "message": messages[worst], "checked": len(rows), "items": rows}


def _worse(a: str, b: str) -> str:
    order = {"valid": 0, "valid_untrusted": 1, "mismatch": 2, "invalid": 3}
    return a if order.get(a, 3) >= order.get(b, 3) else b


def _subject_problems(base_dir: str, body: dict, manifest_files: list[dict] | None, check_files: bool) -> list[str]:
    problems = []
    known = {str(entry.get("path")): str(entry.get("sha256") or "") for entry in manifest_files or []}
    for subject in body.get("subject") or []:
        name = str(subject.get("name") or "")
        digest = str((subject.get("digest") or {}).get("sha256") or "")
        if manifest_files is not None and name in known and known[name] and known[name] != digest:
            problems.append(f"{name}: the manifest lists another digest")
            continue
        if check_files:
            try:
                target = Path(join_path(base_dir, name))
            except ValueError:
                problems.append(f"{name}: not a path inside the archive")
                continue
            if not target.is_file():
                problems.append(f"{name}: missing")
            elif _hash_file(target) != digest:
                problems.append(f"{name}: changed")
    return problems


def attestation_status(base_dir: str) -> dict:
    index = read_json(Path(join_path(base_dir, ATTEST_DIR)) / INDEX_NAME)
    if not index:
        return {"exists": False}
    return {"exists": True, "created_at": index.get("created_at"), "count": len(index.get("items") or []), "key_id": index.get("key_id")}


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 2 or args[0] != "verify":
        print("usage: python -m app.attest verify <archive folder> [trusted data folder | public key .pem] [--no-files]")
        return 2
    check_files = "--no-files" not in args
    rest = [arg for arg in args[2:] if arg != "--no-files"]
    extra = rest[0] if rest else None
    if extra and not Path(extra).exists():
        print(f"{extra} was not found. Give a trusted data folder or a public key .pem file.")
        return 2
    pem = Path(extra).read_bytes() if extra and Path(extra).is_file() else None
    data_dir = extra if extra and Path(extra).is_dir() else None
    result = verify_attestations(args[1], data_dir, pem, check_files=check_files)
    print(json.dumps(result, indent=2))
    if extra:  # with a trusted key named, only that key counts as a pass
        return 0 if result["status"] == "valid" else 1
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
