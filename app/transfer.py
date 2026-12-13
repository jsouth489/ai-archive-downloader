"""Transfer packs: move an archive across a one-way link such as a USB drive or a data diode.

A pack is a folder of numbered chunk files (chunk-00001.bin, ...) of at most the chosen
size, holding the archive's files back to back with no compression, plus:

- INDEX.json: each chunk's size and SHA-256, and each file's path, size, SHA-256 and the
  chunk byte ranges that hold it.
- INDEX.json.sig: an Ed25519 signature over INDEX.json, made with the archive's key.
- TRANSFER.pub: the public key, so the far side can check the signature. Compare its key
  ID with one you trust.

On the far side only Python and the cryptography package are needed:

    python -m app.transfer verify /media/usb/pack
    python -m app.transfer unpack /media/usb/pack /archive [--trust trusted.pub]

Unpack checks every chunk and the signature first, then rebuilds each file under a
temporary name, checks its SHA-256 and only then gives it its real name. Paths that would
leave the destination folder are refused.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from app.dedupe import BackgroundJob

INDEX_NAME = "INDEX.json"
SIG_FILE = "INDEX.json.sig"
PUB_FILE = "TRANSFER.pub"
FORMAT = "offline-ai-archive-transfer-v1"
SIG_FORMAT = "offline-ai-archive-transfer-signature-v1"
MANIFEST_NAME = "ARCHIVE-MANIFEST.json"
CHUNK_IO = 4 * 1024 * 1024
GB = 1_000_000_000
MIN_CHUNK_BYTES = 1024 * 1024


class TransferError(Exception):
    pass


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _crypto():
    try:
        from cryptography.hazmat.primitives import serialization  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover - depends on the install
        raise TransferError("Install the cryptography package to sign or check a transfer pack.") from exc
    return serialization


def _key_id(pem: bytes) -> str:
    serialization = _crypto()
    key = serialization.load_pem_public_key(pem)
    raw = key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()[:16]


def _message(signed: dict) -> bytes:
    return json.dumps(signed, sort_keys=True, separators=(",", ":")).encode("utf-8")


def chunk_name(number: int) -> str:
    return f"chunk-{number:05d}.bin"


def _safe(rel: str) -> PurePosixPath | None:
    pure = PurePosixPath(str(rel or "").replace("\\", "/"))
    if not rel or pure.is_absolute() or ".." in pure.parts or (pure.parts and ":" in pure.parts[0]):
        return None
    return pure


def _sha256(path: Path, cancel=None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(CHUNK_IO), b""):
            if cancel is not None and cancel.is_set():
                raise InterruptedError
            digest.update(block)
    return digest.hexdigest()


def manifest_files(base_dir: str, item_ids: list[str] | None = None) -> list[dict]:
    """Files to pack, taken from the archive's exported manifest."""
    path = Path(base_dir) / MANIFEST_NAME
    if not path.is_file():
        raise TransferError("Export the archive manifest first. A transfer pack holds the files it lists.")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TransferError(f"The manifest could not be read: {exc}") from exc
    wanted = set(item_ids) if item_ids else None
    rows = []
    seen = set()
    for item in manifest.get("items") or []:
        if not isinstance(item, dict) or (wanted is not None and item.get("id") not in wanted):
            continue
        for entry in item.get("files") or []:
            if not isinstance(entry, dict):
                continue
            rel = str(entry.get("path") or "").replace("\\", "/")
            if rel in seen:
                continue
            seen.add(rel)
            rows.append({"path": rel, "size": int(entry.get("size") or 0), "sha256": str(entry.get("sha256") or "").lower(), "item_id": item.get("id")})
    if wanted is not None:
        found = {row["item_id"] for row in rows}
        missing = sorted(wanted - found)
        if missing:
            raise TransferError("These items have no files in the manifest: " + ", ".join(missing[:10]))
    return rows


def check_out_dir(base_dir: str, out_dir: str) -> Path:
    text = (out_dir or "").strip()
    if not text:
        raise TransferError("Choose a folder for the transfer pack.")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise TransferError("Use a full folder path for the transfer pack.")
    base = Path(base_dir).resolve()
    resolved = path.resolve()
    if resolved == base or resolved.is_relative_to(base) or base.is_relative_to(resolved):
        raise TransferError("The pack folder cannot be inside the archive, or hold the archive.")
    if (resolved / INDEX_NAME).exists():
        raise TransferError("That folder already holds a transfer pack. Choose an empty folder.")
    return resolved


def pack(base_dir: str, out_dir: str, data_dir, *, chunk_bytes: int, item_ids: list[str] | None = None, cancel=None, progress=None) -> dict:
    """Write chunks, INDEX.json, its signature and the public key."""
    if chunk_bytes < MIN_CHUNK_BYTES:
        raise TransferError("Chunks must be at least 1 MB.")
    out = check_out_dir(base_dir, out_dir)
    base = Path(base_dir)
    base_resolved = base.resolve()
    files = manifest_files(base_dir, item_ids)
    if not files:
        raise TransferError("The manifest lists no files to pack.")
    for row in files:
        pure = _safe(row["path"])
        source = base.joinpath(*pure.parts) if pure else None
        if source is None or not source.resolve().is_relative_to(base_resolved):
            raise TransferError(f"The manifest path {row['path']} leaves the archive folder.")
        if not source.is_file():
            raise TransferError(f"{row['path']} is listed in the manifest but missing from the archive.")
    out.mkdir(parents=True, exist_ok=True)
    chunks: list[dict] = []
    index_files: list[dict] = []
    state = {"number": 0, "handle": None, "used": 0, "digest": None, "path": None}

    def close_chunk() -> None:
        if state["handle"] is None:
            return
        state["handle"].close()
        final = out / chunk_name(state["number"])
        os.replace(state["path"], final)
        chunks.append({"name": final.name, "size": state["used"], "sha256": state["digest"].hexdigest()})
        state["handle"] = None

    def open_chunk() -> None:
        state["number"] += 1
        path = out / (chunk_name(state["number"]) + ".partial")
        state.update(handle=path.open("wb"), used=0, digest=hashlib.sha256(), path=path)

    written = 0
    try:
        for row in files:
            pure = _safe(row["path"])
            source = base.joinpath(*pure.parts)
            if progress:
                progress(row["path"], written)
            segments = []
            file_digest = hashlib.sha256()
            size = 0
            with source.open("rb") as handle:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise InterruptedError
                    if state["handle"] is None or state["used"] >= chunk_bytes:
                        close_chunk()
                        open_chunk()
                    room = chunk_bytes - state["used"]
                    block = handle.read(min(CHUNK_IO, room))
                    if not block:
                        break
                    if not segments or segments[-1]["chunk"] != state["number"]:
                        segments.append({"chunk": state["number"], "offset": state["used"], "length": 0})
                    state["handle"].write(block)
                    state["digest"].update(block)
                    file_digest.update(block)
                    state["used"] += len(block)
                    segments[-1]["length"] += len(block)
                    size += len(block)
                    written += len(block)
            actual = file_digest.hexdigest()
            if row["sha256"] and actual != row["sha256"]:
                raise TransferError(f"{row['path']} changed since the manifest was exported. Export the manifest again, then pack.")
            index_files.append({"path": row["path"], "size": size, "sha256": actual, "item_id": row["item_id"], "segments": segments})
        close_chunk()
    except BaseException:
        if state["handle"] is not None:
            state["handle"].close()
            Path(state["path"]).unlink(missing_ok=True)
        for chunk in chunks:
            (out / chunk["name"]).unlink(missing_ok=True)
        raise
    index = {
        "format": FORMAT,
        "created_at": _now(),
        "chunk_bytes": chunk_bytes,
        "chunk_count": len(chunks),
        "file_count": len(index_files),
        "total_bytes": written,
        "item_ids": sorted({row["item_id"] for row in files if row.get("item_id")}),
        "chunks": chunks,
        "files": index_files,
        "how_to_check": "python -m app.transfer verify <this folder>",
        "how_to_unpack": "python -m app.transfer unpack <this folder> <destination>",
    }
    index_bytes = (json.dumps(index, indent=2) + "\n").encode("utf-8")
    (out / INDEX_NAME).write_bytes(index_bytes)
    signature = _sign(out, index_bytes, data_dir)
    return {"out_dir": str(out), "chunk_count": len(chunks), "file_count": len(index_files), "total_bytes": written, "key_id": signature["key_id"]}


def _sign(out: Path, index_bytes: bytes, data_dir) -> dict:
    from app.signing import ensure_key  # noqa: PLC0415 - packing side only

    key = ensure_key(data_dir)
    signed = {"format": SIG_FORMAT, "key_id": key["key_id"], "index_sha256": hashlib.sha256(index_bytes).hexdigest()}
    signature = key["private"].sign(_message(signed))
    body = {**signed, "algorithm": "ed25519", "signature": base64.b64encode(signature).decode("ascii")}
    (out / SIG_FILE).write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    (out / PUB_FILE).write_bytes(key["public_pem"])
    return {"key_id": key["key_id"]}


def check_signature(in_dir: str | os.PathLike, trusted_pem: bytes | None = None) -> dict:
    """valid: matches the trusted key you supplied. valid_untrusted: matches the key shipped in the pack."""
    folder = Path(in_dir)
    index_path = folder / INDEX_NAME
    sig_path = folder / SIG_FILE
    if not index_path.is_file():
        return {"status": "invalid", "message": "INDEX.json is missing."}
    if not sig_path.is_file():
        return {"status": "unsigned", "message": "INDEX.json.sig is missing."}
    serialization = _crypto()
    try:
        body = json.loads(sig_path.read_text(encoding="utf-8"))
        signature = base64.b64decode(str(body.get("signature") or ""), validate=True)
        signed = {"format": body.get("format"), "key_id": body.get("key_id"), "index_sha256": body.get("index_sha256")}
    except (OSError, ValueError) as exc:
        return {"status": "invalid", "message": f"The signature file could not be read: {exc}"}
    if signed["index_sha256"] != hashlib.sha256(index_path.read_bytes()).hexdigest():
        return {"status": "invalid", "key_id": signed["key_id"], "message": "INDEX.json changed after it was signed."}
    candidates = []
    if trusted_pem:
        candidates.append(("valid", trusted_pem))
    else:
        shipped = folder / PUB_FILE
        if shipped.is_file():
            candidates.append(("valid_untrusted", shipped.read_bytes()))
    if not candidates:
        return {"status": "invalid", "key_id": signed["key_id"], "message": "No public key was found to check the signature."}
    for status, pem in candidates:
        try:
            serialization.load_pem_public_key(pem).verify(signature, _message(signed))
        except Exception:  # noqa: BLE001, S112 - report below
            continue
        found = _key_id(pem)
        shipped = f"Signed by the key shipped in the pack ({found}). Compare it with a key ID you trust."
        message = "Signed by the key you trust." if status == "valid" else shipped
        return {"status": status, "key_id": found, "message": message}
    return {"status": "invalid", "key_id": signed["key_id"], "message": "The signature does not match the public key."}


def _read_index(folder: Path) -> dict:
    try:
        index = json.loads((folder / INDEX_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TransferError(f"INDEX.json could not be read: {exc}") from exc
    if index.get("format") != FORMAT:
        raise TransferError("This folder does not hold a transfer pack this tool understands.")
    return index


def verify(in_dir: str | os.PathLike, trusted_pem: bytes | None = None, *, cancel=None, progress=None) -> dict:
    """Check the signature, every chunk's size and SHA-256, and that the index is consistent."""
    folder = Path(in_dir)
    signature = check_signature(folder, trusted_pem)
    problems: list[str] = []
    bad_chunks: list[str] = []
    missing: list[str] = []
    checked = 0
    index = None
    if signature["status"] not in {"valid", "valid_untrusted"}:
        problems.append(str(signature.get("message") or "The signature did not verify."))
    try:
        index = _read_index(folder)
    except TransferError as exc:
        problems.append(str(exc))
    if index is not None:
        sizes = {}
        for number, chunk in enumerate(index.get("chunks") or [], start=1):
            name = str(chunk.get("name") or "")
            if name != chunk_name(number):
                problems.append(f"Chunk {number} has an unexpected name.")
                continue
            path = folder / name
            sizes[number] = int(chunk.get("size") or 0)
            if progress:
                progress(name)
            if not path.is_file():
                missing.append(name)
                continue
            if path.stat().st_size != sizes[number] or _sha256(path, cancel) != str(chunk.get("sha256") or ""):
                bad_chunks.append(name)
                continue
            checked += 1
        for entry in index.get("files") or []:
            rel = str(entry.get("path") or "")
            if _safe(rel) is None:
                problems.append(f"The path {rel} would leave the destination folder.")
                continue
            total = 0
            for segment in entry.get("segments") or []:
                number = int(segment.get("chunk") or 0)
                offset = int(segment.get("offset") or 0)
                length = int(segment.get("length") or 0)
                if number not in sizes or offset < 0 or length < 0 or offset + length > sizes[number]:
                    problems.append(f"{rel} points outside its chunks.")
                    break
                total += length
            else:
                if total != int(entry.get("size") or 0):
                    problems.append(f"{rel} has segments that do not add up to its size.")
    if missing:
        problems.append(f"{len(missing)} chunk(s) are missing")
    if bad_chunks:
        problems.append(f"{len(bad_chunks)} chunk(s) do not match their SHA-256")
    ok = not problems
    return {
        "ok": ok,
        "verdict": "Passed. Every chunk and the signature check out." if ok else "Failed: " + "; ".join(problems[:10]) + ".",
        "signature": signature,
        "chunks_checked": checked,
        "chunk_count": len((index or {}).get("chunks") or []),
        "file_count": len((index or {}).get("files") or []),
        "missing": missing,
        "bad_chunks": bad_chunks,
        "problems": problems[:50],
    }


def unpack(in_dir: str | os.PathLike, dest: str | os.PathLike, trusted_pem: bytes | None = None, *, cancel=None, progress=None) -> dict:
    """Verify the pack, then rebuild each file in dest and check its SHA-256."""
    folder = Path(in_dir)
    report = verify(folder, trusted_pem, cancel=cancel)
    if not report["ok"]:
        raise TransferError("The pack did not verify, so nothing was unpacked. " + report["verdict"])
    index = _read_index(folder)
    target_root = Path(dest).expanduser()
    if not target_root.is_absolute():
        raise TransferError("Use a full folder path for the destination.")
    target_root.mkdir(parents=True, exist_ok=True)
    root = target_root.resolve()
    if root == folder.resolve() or root.is_relative_to(folder.resolve()):
        raise TransferError("Unpack to a folder outside the pack.")
    written = 0
    skipped = 0
    errors: list[dict] = []
    for entry in index.get("files") or []:
        rel = str(entry.get("path") or "")
        pure = _safe(rel)
        target = root.joinpath(*pure.parts) if pure else None
        if target is None or not target.resolve().is_relative_to(root):
            errors.append({"path": rel, "message": "Refused a path that leaves the destination folder."})
            continue
        expected = str(entry.get("sha256") or "")
        if progress:
            progress(rel)
        if target.is_file():
            if target.stat().st_size == int(entry.get("size") or 0) and _sha256(target, cancel) == expected:
                skipped += 1
            else:
                errors.append({"path": rel, "message": "A different file is already there, so it was left alone."})
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + ".unpack-partial")
        digest = hashlib.sha256()
        try:
            with temp.open("wb") as out:
                for segment in entry.get("segments") or []:
                    with (folder / chunk_name(int(segment["chunk"]))).open("rb") as handle:
                        handle.seek(int(segment["offset"]))
                        left = int(segment["length"])
                        while left:
                            if cancel is not None and cancel.is_set():
                                raise InterruptedError
                            block = handle.read(min(CHUNK_IO, left))
                            if not block:
                                raise TransferError(f"A chunk ended early while rebuilding {rel}.")
                            out.write(block)
                            digest.update(block)
                            left -= len(block)
            if digest.hexdigest() != expected:
                temp.unlink(missing_ok=True)
                errors.append({"path": rel, "message": "The rebuilt file did not match its SHA-256, so it was not kept."})
                continue
            os.replace(temp, target)
            written += 1
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    return {"ok": not errors, "written": written, "skipped": skipped, "errors": errors[:50], "dest": str(root), "signature": report["signature"]}


class TransferJob(BackgroundJob):
    name = "archive-transfer"

    def start_pack(
        self,
        base_dir: str,
        out_dir: str,
        chunk_gb: float,
        item_ids: list[str] | None = None,
        *,
        background: bool = True,
        chunk_bytes: int | None = None,
    ) -> dict:
        size = int(chunk_bytes if chunk_bytes is not None else float(chunk_gb) * GB)
        if size < MIN_CHUNK_BYTES:
            raise TransferError("Chunks must be at least 1 MB.")
        check_out_dir(base_dir, out_dir)
        files = manifest_files(base_dir, item_ids)
        total = sum(row["size"] for row in files)

        def work() -> dict:
            try:
                result = pack(
                    base_dir, out_dir, self.data_dir, chunk_bytes=size, item_ids=item_ids, cancel=self._cancel,
                    progress=lambda rel, done: self._set(current=rel, bytes_done=done),
                )
            except TransferError as exc:
                return {"status": "failed", "message": str(exc)}
            return {"result": result, "bytes_done": result["total_bytes"]}

        return self._launch({"mode": "pack", "out_dir": out_dir, "bytes_total": total, "bytes_done": 0, "files_total": len(files)}, work, background)

    def start_verify(self, in_dir: str, *, background: bool = True) -> dict:
        folder = Path((in_dir or "").strip()).expanduser()
        if not in_dir or not folder.is_absolute():
            raise TransferError("Use a full folder path for the pack.")
        if not (folder / INDEX_NAME).is_file():
            raise TransferError("No INDEX.json in that folder, so it is not a transfer pack.")

        def work() -> dict:
            report = verify(folder, None, cancel=self._cancel, progress=lambda name: self._set(current=name))
            return {"report": report, "status": "done" if report["ok"] else "verify_failed"}

        return self._launch({"mode": "verify", "in_dir": str(folder)}, work, background)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    trusted = None
    if "--trust" in args:
        at = args.index("--trust")
        if at + 1 >= len(args):
            print("--trust needs a public key file")
            return 2
        trusted = Path(args[at + 1]).read_bytes()
        del args[at : at + 2]
    usage = "usage: python -m app.transfer verify PACK_DIR [--trust KEY.pub]\n       python -m app.transfer unpack PACK_DIR DEST_DIR [--trust KEY.pub]"
    if len(args) < 2 or args[0] not in {"verify", "unpack"} or (args[0] == "unpack" and len(args) < 3):
        print(usage)
        return 2
    try:
        if args[0] == "verify":
            result = verify(args[1], trusted)
        else:
            result = unpack(args[1], args[2], trusted)
    except TransferError as exc:
        print(json.dumps({"ok": False, "message": str(exc)}, indent=2))
        return 1
    print(json.dumps(result, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
