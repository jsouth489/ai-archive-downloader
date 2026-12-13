"""Build a preloaded drive: a copy of chosen archived items that can be handed to someone else.

The builder copies only files the archive's signed manifest lists, checks each copy's SHA-256,
then writes a fresh ARCHIVE-MANIFEST.json, SHA256SUMS and signature for what is on the drive,
plus README-FIRST.txt and LICENSES.csv.

Items are left off unless their license plainly allows passing them on: restricted
(non-commercial or research only), custom or unknown licenses and gated repos are excluded unless
the caller sets allow_restricted, and every exclusion is recorded with its reason. This check
reads the catalog's license label only. It is not legal advice, and whoever sells or gives away a
drive should read each license.
"""

from __future__ import annotations

import csv
import io
import json
import os
import shutil
import threading
from datetime import UTC, datetime
from pathlib import Path

from app.manifest import MANIFEST_NAME, SUMS_NAME, export_manifest
from app.mirror import MirrorError, _sha256, check_target, safe_relative
from app.risk import license_kind
from app.signing import SIG_NAME, SigningUnavailable, sign_archive, verify_signature

README_NAME = "README-FIRST.txt"
LICENSES_NAME = "LICENSES.csv"
MAX_ERRORS = 50
OPEN_KINDS = {"open"}


class DriveError(Exception):
    pass


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def blocked_reason(item: dict) -> str:
    """Why an item may not go on a drive that is passed on, or "" when its label allows it."""
    kind = license_kind(item.get("license") or "")
    if item.get("gated"):
        return "Gated repo: its maker requires each person to accept terms before downloading."
    if kind == "restricted":
        return "Non-commercial or research-only license."
    if kind == "custom":
        return "Custom license terms that need reading before redistribution."
    if kind == "unknown":
        return "The license is not known."
    return ""


def redistribution_report(items: list[dict], records: dict, manifest: dict | None = None) -> list[dict]:
    """One row per archived item: whether its license label allows putting it on a drive."""
    in_manifest = None
    if manifest is not None:
        in_manifest = {row.get("id") for row in manifest.get("items") or [] if isinstance(row, dict) and row.get("files")}
    rows = []
    from app.manifest import _tracked  # noqa: PLC0415 - the same rule the license report uses

    for item in items:
        record = records.get(item["id"]) or {}
        if in_manifest is not None:
            if item["id"] not in in_manifest:
                continue
        elif not _tracked(item, record):
            continue
        reason = blocked_reason(item)
        rows.append({
            "id": item["id"],
            "name": item.get("name") or item["id"],
            "license": item.get("license") or "",
            "license_kind": license_kind(item.get("license") or ""),
            "gated": bool(item.get("gated")),
            "allowed": not reason,
            "reason": reason,
        })
    return rows


def _licenses_csv(items: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["id", "name", "license", "license_kind", "gated", "source"])
    for item in items:
        cells = [item["id"], item.get("name") or "", item.get("license") or "", license_kind(item.get("license") or ""),
                 "yes" if item.get("gated") else "no", item.get("src") or item.get("download_url") or ""]
        writer.writerow(["'" + c if str(c).startswith(("=", "+", "-", "@", "\t", "\r")) else c for c in cells])
    return out.getvalue()


def _readme(items: list[dict], excluded: list[dict], key_id: str, allow_restricted: bool) -> str:
    lines = [
        "OFFLINE AI ARCHIVE DRIVE",
        "========================",
        "",
        f"Built {_now()} with Offline AI Archive. This drive holds {len(items)} items.",
        "",
        "CHECK THE DRIVE",
        "---------------",
        "Every file is listed with its SHA-256 in SHA256SUMS and ARCHIVE-MANIFEST.json.",
        "The manifest is signed with Ed25519. The public key is ARCHIVE-MANIFEST.pub.",
        f"Signing key ID: {key_id or 'unsigned'}. Compare it with the key ID the seller published.",
        "",
        "  On Linux or macOS, from this folder:   sha256sum -c SHA256SUMS",
        "  With Offline AI Archive installed:     python -m app.signing /path/to/this/drive",
        "",
        "No network connection is needed for either check.",
        "",
        "WHAT IS ON THE DRIVE",
        "--------------------",
    ]
    for item in items:
        lines.append(f"- {item.get('name') or item['id']}  [{item.get('license') or 'Unknown license'}]  {item.get('relpath') or ''}")
    lines += [
        "",
        "LICENSES",
        "--------",
        "Each item keeps its own license, listed above and in LICENSES.csv. Read a license before using,",
        "changing or passing on that item. The licenses come from each maker, not from this drive's builder.",
    ]
    if allow_restricted:
        lines.append("Some items have non-commercial, research-only, custom or gated terms. Check that you may use them.")
    if excluded:
        lines += ["", "LEFT OFF THIS DRIVE", "-------------------"]
        for row in excluded:
            lines.append(f"- {row['name']}: {row['reason']}")
    return "\n".join(lines) + "\n"


class DriveJob:
    def __init__(self, data_dir: str | os.PathLike):
        self.data_dir = data_dir
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self.state: dict = {"status": "idle"}

    def status(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self.state))

    def _set(self, **values) -> None:
        with self._lock:
            self.state.update(values)

    def _error(self, path: str, message: str) -> None:
        with self._lock:
            self.state["failed"] = self.state.get("failed", 0) + 1
            errors = self.state.setdefault("errors", [])
            if len(errors) < MAX_ERRORS:
                errors.append({"path": path, "message": message})

    def plan(self, base_dir: str, items: list[dict], item_ids: list[str] | None, allow_restricted: bool) -> tuple[list[dict], list[dict], list[dict], dict]:
        """Return (included items, their manifest rows, excluded rows, manifest)."""
        base = Path(base_dir)
        manifest_path = base / MANIFEST_NAME
        if not manifest_path.is_file():
            raise DriveError("Export the archive manifest first. The drive is built from what it lists.")
        signature = verify_signature(str(base), self.data_dir)
        if signature["status"] == "invalid":
            raise DriveError("The archive manifest signature does not match, so no drive was built: " + signature.get("message", ""))
        if signature["status"] == "unsigned":
            raise DriveError("The archive manifest is not signed, so no drive was built. Export the manifest again to sign it.")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise DriveError(f"The manifest could not be read: {exc}") from exc
        rows = {row.get("id"): row for row in manifest.get("items") or [] if isinstance(row, dict)}
        by_id = {item["id"]: item for item in items}
        wanted = list(dict.fromkeys(item_ids)) if item_ids else [key for key in rows if key in by_id]
        included, included_rows, excluded = [], [], []
        for item_id in wanted:
            item = by_id.get(item_id)
            if item is None:
                excluded.append({"id": item_id, "name": item_id, "reason": "Not in the catalog."})
                continue
            row = rows.get(item_id)
            if not row or not row.get("files"):
                excluded.append({"id": item_id, "name": item.get("name") or item_id, "reason": "No files for it in the archive manifest."})
                continue
            reason = blocked_reason(item)
            if reason and not allow_restricted:
                excluded.append({"id": item_id, "name": item.get("name") or item_id, "reason": reason})
                continue
            included.append(item)
            included_rows.append(row)
        if not included:
            raise DriveError("None of the chosen items can go on the drive. See the redistribution check for why.")
        return included, included_rows, excluded, manifest

    def start(self, base_dir: str, target: str, items: list[dict], records: dict, item_ids: list[str] | None = None,
              allow_restricted: bool = False, *, background: bool = True) -> dict:
        try:
            destination = check_target(base_dir, target)
        except MirrorError as exc:
            raise DriveError(str(exc).replace("mirror", "drive")) from exc
        included, included_rows, excluded, _ = self.plan(base_dir, items, item_ids, allow_restricted)
        files = [entry for row in included_rows for entry in row.get("files") or [] if isinstance(entry, dict)]
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise DriveError("A drive build is already running.")
            self._cancel.clear()
            self.state = {
                "status": "running",
                "target": str(destination),
                "started_at": _now(),
                "allow_restricted": bool(allow_restricted),
                "included": [item["id"] for item in included],
                "excluded": excluded,
                "files_total": len(files),
                "files_done": 0,
                "bytes_total": sum(int(entry.get("size") or 0) for entry in files),
                "bytes_done": 0,
                "copied": 0,
                "skipped": 0,
                "failed": 0,
                "current": "",
                "errors": [],
            }
        args = (Path(base_dir), destination, files, included, records, excluded, allow_restricted)
        if background:
            with self._lock:
                self._thread = threading.Thread(target=self._run, args=args, daemon=True, name="archive-drive")
                self._thread.start()
        else:
            self._run(*args)
        return self.status()

    def cancel(self) -> dict:
        self._cancel.set()
        return self.status()

    def wait(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _run(self, base: Path, destination: Path, files: list[dict], included: list[dict], records: dict,
             excluded: list[dict], allow_restricted: bool) -> None:
        try:
            destination.mkdir(parents=True, exist_ok=True)
            for entry in files:
                if self._cancel.is_set():
                    raise InterruptedError
                self._one(base, destination, entry)
            if self.status().get("failed"):
                self._set(status="failed", finished_at=_now(), current="",
                          message="Some files could not be copied, so the drive manifest was not written.")
                return
            self._set(current="Writing the drive manifest")
            drive_records = {item["id"]: {**(records.get(item["id"]) or {}), "status": "completed"} for item in included}
            export_manifest(str(destination), included, drive_records)
            key_id = ""
            try:
                key_id = sign_archive(str(destination), self.data_dir).get("key_id", "")
            except SigningUnavailable as exc:
                self._set(signature_message=str(exc))
            (destination / LICENSES_NAME).write_text(_licenses_csv(included), encoding="utf-8", newline="")
            (destination / README_NAME).write_text(_readme(included, excluded, key_id, allow_restricted), encoding="utf-8")
            check = verify_signature(str(destination), self.data_dir)
            self._set(status="done", finished_at=_now(), current="", key_id=key_id, signature=check.get("status"))
        except InterruptedError:
            self._set(status="cancelled", finished_at=_now(), current="")
        except Exception as exc:  # noqa: BLE001 - any error must not leave the build shown as running
            self._set(status="failed", finished_at=_now(), current="", message=str(exc) or type(exc).__name__)

    def _one(self, base: Path, destination: Path, entry: dict) -> None:
        rel = str(entry.get("path") or "")
        expected = str(entry.get("sha256") or "").lower()
        size = int(entry.get("size") or 0)
        pure = safe_relative(rel)
        self._set(current=rel)
        try:
            if pure is None or pure.name in {MANIFEST_NAME, SUMS_NAME, SIG_NAME}:
                self._error(rel, "Skipped a path that leaves the archive folder.")
                return
            source = base.joinpath(*pure.parts)
            target = destination.joinpath(*pure.parts)
            if not target.resolve().is_relative_to(destination) or not source.resolve().is_relative_to(base.resolve()):
                self._error(rel, "Skipped a path that leaves the archive folder.")
                return
            if not source.is_file():
                self._error(rel, "Missing in the archive.")
                return
            if target.is_file() and target.stat().st_size == source.stat().st_size and expected and _sha256(target, self._cancel) == expected:
                with self._lock:
                    self.state["skipped"] += 1
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_name(target.name + ".drive-partial")
            shutil.copy2(source, temp)
            actual = _sha256(temp, self._cancel)
            if expected and actual != expected:
                temp.unlink(missing_ok=True)
                self._error(rel, "The copy does not match the manifest checksum, so it was not kept.")
                return
            os.replace(temp, target)
            with self._lock:
                self.state["copied"] += 1
        except InterruptedError:
            raise
        except OSError as exc:
            self._error(rel, str(exc))
        finally:
            with self._lock:
                self.state["files_done"] += 1
                self.state["bytes_done"] += size
