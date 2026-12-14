"""Portable air-gapped archive manifest.

Export writes ARCHIVE-MANIFEST.json and a paired SHA256SUMS file. Verify reads
that manifest from disk and checks sizes and SHA256 digests. It does not open
a network connection.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

from app.catalog import item_status
from app.commands import git_clone_url
from app.paths import is_os_junk, join_path
from app.util import atomic_write_json

MANIFEST_NAME = "ARCHIVE-MANIFEST.json"
SUMS_NAME = "SHA256SUMS"
SKIP_NAMES = {
    ".download-complete.json",
    MANIFEST_NAME,
    SUMS_NAME,
    "SHA256SUMS-INDEX.txt",
    "ARCHIVE-MANIFEST.json.sig",
    "ARCHIVE-MANIFEST.pub",
    "AI-BOM.cdx.json",
    "AI-BOM.cdx.json.sig",
}
TRACKED = {"completed", "on_nas", "started"}


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _tracked(item: dict, record: dict | None) -> bool:
    record = record or {}
    status = item_status(item, record)
    if status in TRACKED or record.get("status") in TRACKED:
        return True
    if record.get("on_nas") or record.get("pinned_revision") or record.get("resolved_revision"):
        return True
    if record.get("checksum_status") or record.get("captured_relpath"):
        return True
    return False


def _hash_file(path: Path, cancel=None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            if cancel is not None and cancel.is_set():
                raise InterruptedError("stopped")
            digest.update(chunk)
    return digest.hexdigest()


def plan_export(base_dir: str, items: list[dict], records: dict) -> dict:
    """How many files and bytes an export will read, from a quick walk with no hashing."""
    base = Path(base_dir)
    files = 0
    total = 0
    for item in items:
        record = records.get(item["id"]) or {}
        if not _tracked(item, record):
            continue
        rels = [item.get("relpath") or ""]
        captured = record.get("captured_relpath") or ""
        if captured and captured != item.get("relpath"):
            rels.append(captured)
        for rel in rels:
            for path in _paths_for(base, rel):
                try:
                    total += path.stat().st_size
                except OSError:
                    continue
                files += 1
    return {"files_total": files, "bytes_total": total}


class HashCache:
    """Remember each file's SHA256 by path, size and modification time.

    Export reuses a digest only while the file's size and modification time are unchanged,
    the same quick check rsync makes. The scrub and Offline Verify still read every byte.
    The cache lives in the app data folder, never in the archive.
    """

    FORMAT = "offline-ai-archive-hash-cache-v1"

    def __init__(self, path: Path | str | None):
        self.path = Path(path) if path else None
        self.rows: dict[str, list] = {}
        self.hits = 0
        self.misses = 0
        if self.path and self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            if isinstance(data, dict) and data.get("format") == self.FORMAT and isinstance(data.get("files"), dict):
                self.rows = data["files"]

    def digest(self, path: Path, cancel=None) -> str:
        info = path.stat()
        key = str(path)
        known = self.rows.get(key)
        if isinstance(known, list) and len(known) == 3 and known[0] == info.st_size and known[1] == info.st_mtime_ns:
            self.hits += 1
            return str(known[2])
        self.misses += 1
        value = _hash_file(path, cancel)
        self.rows[key] = [info.st_size, info.st_mtime_ns, value]
        return value

    def save(self) -> None:
        if not self.path:
            return
        try:
            atomic_write_json(self.path, {"format": self.FORMAT, "files": self.rows})
        except OSError:
            pass  # a cache that cannot be written only makes the next export slower


def _paths_for(base: Path, rel: str) -> list[Path]:
    if not rel:
        return []
    target = Path(join_path(str(base), rel))
    paths: list[Path] = []
    if target.is_file():
        paths = [target]
    elif target.is_dir():
        for child in sorted(target.rglob("*")):
            if not child.is_file():
                continue
            if child.name in SKIP_NAMES or child.name.endswith(".download-complete.json") or {".logs", ".parity"} & set(child.relative_to(target).parts):
                continue
            if is_os_junk(child.relative_to(target), child):
                continue
            paths.append(child)
    return paths


def _files_for(base: Path, rel: str, cache: HashCache | None = None, progress=None, cancel=None) -> list[dict]:
    rows = []
    for path in _paths_for(base, rel):
        try:
            rel_path = path.relative_to(base).as_posix()
        except ValueError:
            rel_path = rel
        size = path.stat().st_size
        if progress:
            progress(rel_path, 0)
        digest = cache.digest(path, cancel) if cache else _hash_file(path, cancel)
        rows.append({"path": rel_path, "size": size, "sha256": digest})
        if progress:
            progress(rel_path, size)
    return rows


def _locked_wheel_names(base: Path, rel: str) -> list[str]:
    try:
        lock = json.loads(Path(join_path(str(base), rel), "WHEELS.lock.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return sorted({str(row.get("name")) for row in lock.get("wheels") or [] if isinstance(row, dict) and row.get("name")})


def offline_restore(item: dict, record: dict, base: Path, sep: str = "/") -> str:
    """How to use the archived copy with no network. sep is "/" for Linux and macOS, "\\" for Windows."""
    method = item.get("method") or ""
    rel = item.get("relpath") or ""
    path = rel.replace("/", sep)
    if method == "docker":
        return f"docker load -i {path}"
    if method == "pip":
        names = _locked_wheel_names(base, rel) or list(item.get("packages") or [])
        return f"pip install --no-index --find-links {path} {' '.join(names)}".rstrip()
    if method == "git":
        return f"Already local: the git work tree is at {path}. No clone is needed."
    if method in {"hf_snapshot", "hf_files"}:
        return f"Already local: the model files are at {path}. No hf download is needed."
    if method == "http":
        return f"Already local: the file is at {path}."
    if method == "modelscope":
        return f"Already local: the ModelScope files are at {path}. No download is needed."
    if method == "ollama":
        return f"Already local: the Ollama blobs and manifest.json are at {path}. Copy them into an Ollama models folder to serve the model."
    captured = (record or {}).get("captured_relpath") or ""
    if captured:
        return f"Manual install from this archived file, do not run it from the app: {captured.replace('/', sep)}"
    return "Not captured yet. Copy the installer into the archive from the Manual tab."


def restore_command(item: dict, revision: str) -> str:
    rel = item.get("relpath") or ""
    method = item.get("method") or ""
    rev = (revision or "").strip()
    if method in {"hf_snapshot", "hf_files"}:
        parts = ["hf", "download", item.get("src") or ""]
        if rev:
            parts.extend(["--revision", rev])
        for pattern in item.get("include") or []:
            parts.extend(["--include", pattern])
        parts.extend(["--local-dir", rel])
        return " ".join(parts)
    if method == "git":
        url = git_clone_url(item.get("src") or "")
        command = f"git clone {url} {rel}"
        if rev:
            command += f" && git -C {rel} checkout {rev}"
        return command
    if method == "docker" and item.get("docker_image"):
        image = str(item["docker_image"]).split("@")[0]
        if rev.startswith("sha256:"):
            base = image.rsplit(":", 1)[0] if ":" in image.split("/")[-1] else image
            return f"docker pull {base}@{rev} && docker save -o {rel} {base}@{rev}"
        return f"docker pull {image} && docker save -o {rel} {image}"
    if method == "http" and item.get("download_url"):
        return f"curl -L -C - --create-dirs -o {rel} {item['download_url']}"
    if method == "pip":
        packages = " ".join(item.get("packages") or [])
        return f"pip download {packages} -d {rel}"
    if method == "modelscope":
        return f"modelscope download --model {item.get('src') or ''} --revision {rev or 'master'} --local_dir {rel}"
    if method == "ollama":
        return f"ollama pull {str(item.get('src') or '').removeprefix('library/')}"
    return f"Manual copy. Place the files at {rel}"


def export_manifest(
    base_dir: str, items: list[dict], records: dict, policy: dict | None = None, cache: HashCache | None = None, progress=None, cancel=None
) -> dict:
    base = Path(base_dir)
    base.mkdir(parents=True, exist_ok=True)
    rows = []
    sums = []
    for item in items:
        record = records.get(item["id"]) or {}
        if not _tracked(item, record):
            continue
        pinned = (record.get("pinned_revision") or item.get("pinned_revision") or "").strip()
        resolved = (record.get("resolved_revision") or "").strip()
        revision = pinned or resolved
        files = _files_for(base, item.get("relpath") or "", cache, progress, cancel)
        captured = record.get("captured_relpath") or ""
        if captured and captured != item.get("relpath"):
            files = files + _files_for(base, captured, cache, progress, cancel)
        sums.extend(files)
        source = item.get("src") or item.get("download_url") or ""
        rows.append(
            {
                "id": item["id"],
                "name": item.get("name") or item["id"],
                "source": source,
                "page_url": item.get("page_url") or "",
                "method": item.get("method") or "",
                "category": item.get("category") or "",
                "maker": item.get("maker") or "",
                "suite": item.get("suite"),
                "tier": item.get("tier") or "",
                "license": item.get("license") or "",
                "status": item_status(item, record),
                "pinned_revision": pinned,
                "resolved_revision": resolved,
                "relpath": item.get("relpath") or "",
                "size_bytes_est": int(item.get("size_bytes_est") or 0),
                "files": files,
                "restore_command": restore_command(item, revision),
                "offline_restore": offline_restore(item, record, base),
                "windows_command": offline_restore(item, record, base, sep="\\"),
                "verify_command": f"sha256sum -c {SUMS_NAME}",
            }
        )
    payload = {
        "format": "offline-ai-archive-manifest-v5",
        "created_at": _now(),
        "archive_root": base_dir,
        "offline": True,
        "item_count": len(rows),
        "file_count": len(sums),
        "verify_command": f"sha256sum -c {SUMS_NAME}",
        "notes": [
            "Self-contained archive manifest. Offline Verify Mode reads this file and checks every listed file on disk.",
            "It does not contact Hugging Face, GitHub, or any other network service.",
            "offline_restore uses only the files in this archive. restore_command is the online recipe that made them.",
            "windows_command is the same offline line with Windows path separators.",
            "Restore commands are single-stream. HTTP uses one curl range resume, which is the safe pattern on SMB.",
            f"Check the paired digest list with: sha256sum -c {SUMS_NAME}",
        ],
        "items": rows,
    }
    if policy:
        payload["policy"] = policy
    if cache:
        cache.save()
    atomic_write_json(base / MANIFEST_NAME, payload)
    lines = [f"{row['sha256']}  {row['path']}\n" for row in sums]
    (base / SUMS_NAME).write_text("".join(lines), encoding="utf-8")
    return payload


def verify_manifest(base_dir: str) -> dict:
    """Read ARCHIVE-MANIFEST.json from disk and check every listed file. No network."""
    path = Path(join_path(base_dir, MANIFEST_NAME))
    if not path.is_file():
        raise FileNotFoundError("ARCHIVE-MANIFEST.json is not in the archive folder. Export one first.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FileNotFoundError(f"ARCHIVE-MANIFEST.json could not be read: {exc}") from exc
    base = Path(base_dir)
    passed = 0
    missing = 0
    mismatch = 0
    files = []
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        for entry in item.get("files") or []:
            if not isinstance(entry, dict):
                continue
            rel = str(entry.get("path") or "")
            expected = str(entry.get("sha256") or "").lower()
            try:
                expected_size = int(entry.get("size") or 0)
            except (TypeError, ValueError):
                expected_size = 0
            target = Path(join_path(str(base), rel)) if rel else None
            row = {
                "id": item.get("id"),
                "path": rel,
                "expected_sha256": expected,
                "expected_size": expected_size,
            }
            if target is None or not target.is_file():
                missing += 1
                row["status"] = "missing"
                files.append(row)
                continue
            actual_size = target.stat().st_size
            actual = _hash_file(target)
            row["actual_sha256"] = actual
            row["actual_size"] = actual_size
            size_bad = bool(expected_size) and actual_size != expected_size
            if not expected or actual != expected or size_bad:
                mismatch += 1
                row["status"] = "mismatch"
            else:
                passed += 1
                row["status"] = "pass"
            files.append(row)
    return {
        "ok": missing == 0 and mismatch == 0,
        "passed": passed,
        "missing": missing,
        "mismatch": mismatch,
        "checked": passed + missing + mismatch,
        "files": files,
        "manifest": MANIFEST_NAME,
    }
