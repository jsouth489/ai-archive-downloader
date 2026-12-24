"""Restore drill: prove the mirror can stand in for the archive, and copy files back from it.

The drill reads the archive's ARCHIVE-MANIFEST.json (or the mirror's copy when the archive
has lost it) and checks that the mirror holds every listed file with the right size and
SHA-256, that the manifest, SHA256SUMS and signature files are there, and that the
signature on the mirror verifies. It only reads.

Restore copies files from the mirror back into the archive. It touches only files that are
missing or do not match the manifest, checks the mirror copy before using it, writes to a
temporary name, checks the result and only then gives it its real name. A file that
already matches is never overwritten.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

from app.dedupe import BackgroundJob, sha256_file
from app.mirror import MirrorError, check_target, safe_relative
from app.signing import ARCHIVE_PUB, SIG_NAME, verify_signature

MANIFEST_NAME = "ARCHIVE-MANIFEST.json"
SUMS_NAME = "SHA256SUMS"
REQUIRED_FILES = (MANIFEST_NAME, SUMS_NAME, SIG_NAME, ARCHIVE_PUB)
MAX_LISTED = 200


class RestoreError(Exception):
    pass


def _load_manifest(base: Path, mirror: Path) -> tuple[dict, str]:
    for folder, source in ((base, "archive"), (mirror, "mirror")):
        path = folder / MANIFEST_NAME
        if path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8")), source
            except (OSError, ValueError) as exc:
                raise RestoreError(f"The manifest in the {source} could not be read: {exc}") from exc
    raise RestoreError("Neither the archive nor the mirror has ARCHIVE-MANIFEST.json. Export the manifest and mirror first.")


def _entries(manifest: dict) -> list[dict]:
    rows = []
    for item in manifest.get("items") or []:
        if not isinstance(item, dict):
            continue
        for entry in item.get("files") or []:
            if isinstance(entry, dict):
                rows.append({**entry, "item_id": item.get("id")})
    return rows


def _size(entry: dict) -> int:
    try:
        return int(entry.get("size") or 0)
    except (TypeError, ValueError):
        return 0


def _matches(path: Path, size: int, digest: str, cancel=None) -> bool:
    if not path.is_file():
        return False
    if size and path.stat().st_size != size:
        return False
    return bool(digest) and sha256_file(path, cancel) == digest


def _digest_bytes(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def drill(base_dir: str, mirror_dir: str, data_dir=None, *, cancel=None, progress=None) -> dict:
    """Check that the mirror alone could replace the archive. Reads only."""
    mirror = check_target(base_dir, mirror_dir)
    base = Path(base_dir)
    if not mirror.is_dir():
        raise RestoreError("The mirror folder was not found.")
    manifest, source = _load_manifest(base, mirror)
    entries = _entries(manifest)
    missing: list[dict] = []
    bad: list[dict] = []
    unsafe: list[str] = []
    passed = 0
    for entry in entries:
        rel = str(entry.get("path") or "")
        pure = safe_relative(rel)
        if pure is None:
            unsafe.append(rel)
            continue
        if progress:
            progress(rel)
        target = mirror.joinpath(*pure.parts)
        expected = str(entry.get("sha256") or "").lower()
        size = _size(entry)
        if not target.is_file():
            if len(missing) < MAX_LISTED:
                missing.append({"path": rel, "item_id": entry.get("item_id")})
            else:
                missing.append({"path": rel})
            continue
        if _matches(target, size, expected, cancel):
            passed += 1
        else:
            bad.append({"path": rel, "item_id": entry.get("item_id"), "reason": "size or SHA-256 does not match the manifest"})
    absent = [name for name in REQUIRED_FILES if not (mirror / name).is_file()]
    signature = verify_signature(str(mirror), data_dir)
    # Same rule as restore(): only a manifest signed by this computer's key passes.
    signature_ok = signature.get("status") == "valid"
    manifest_current = True
    if (base / MANIFEST_NAME).is_file() and (mirror / MANIFEST_NAME).is_file():
        manifest_current = _digest_bytes(base / MANIFEST_NAME) == _digest_bytes(mirror / MANIFEST_NAME)
    ok = not missing and not bad and not unsafe and not absent and signature_ok and manifest_current
    problems = []
    if missing:
        problems.append(f"{len(missing)} file(s) are missing from the mirror")
    if bad:
        problems.append(f"{len(bad)} file(s) on the mirror do not match the manifest")
    if unsafe:
        problems.append(f"{len(unsafe)} manifest path(s) leave the archive folder and were not checked")
    if absent:
        problems.append("the mirror lacks " + ", ".join(absent))
    if not signature_ok:
        problems.append("the mirror's manifest signature did not verify: " + str(signature.get("message") or signature.get("status")))
    if not manifest_current:
        problems.append("the mirror holds an older manifest than the archive, so mirror again")
    from app.gguf_smoke import check_gguf_tree

    gguf_run = check_gguf_tree(mirror)
    if not gguf_run["ok"]:
        ok = False
        problems.append("an archived GGUF on the mirror did not load")
    untested = int(gguf_run.get("untested") or 0)
    note = f" {untested} model file(s) on it were not loaded here, so this does not show that they run." if untested else ""
    verdict = (
        "Passed. Every file matches, so the mirror can stand in for the archive." + note
        if ok
        else "Failed. The mirror cannot stand in for the archive yet: " + "; ".join(problems) + "."
    )
    return {
        "ok": ok,
        "verdict": verdict,
        "manifest_source": source,
        "checked": len(entries),
        "passed": passed,
        "missing_count": len(missing),
        "mismatch_count": len(bad),
        "missing": missing[:MAX_LISTED],
        "mismatch": bad[:MAX_LISTED],
        "unsafe_paths": unsafe[:MAX_LISTED],
        "required_missing": absent,
        "signature": signature,
        "manifest_current": manifest_current,
        "gguf_run": gguf_run,
        "mirror": str(mirror),
    }


def restore(base_dir: str, mirror_dir: str, paths: list[str] | None = None, *, data_dir=None, cancel=None, on_error=None, progress=None) -> dict:
    """Copy missing or damaged files back from the mirror. Files that already match stay as they are."""
    mirror = check_target(base_dir, mirror_dir)
    base = Path(base_dir)
    if not mirror.is_dir():
        raise RestoreError("The mirror folder was not found.")
    manifest, source = _load_manifest(base, mirror)
    if source == "mirror":
        # The manifest decides which archive files get replaced, so one that only the
        # mirror holds must be signed by this computer's key, not just by a key it ships.
        signature = verify_signature(str(mirror), data_dir)
        if signature.get("status") != "valid":
            raise RestoreError(
                "The archive has no manifest, and the mirror's manifest is not signed by this computer's key, "
                "so nothing was restored. " + str(signature.get("message") or "")
            )
    wanted = {str(path).replace("\\", "/") for path in paths} if paths else None
    restored = 0
    skipped = 0
    failed = 0
    bytes_restored = 0

    def fail(rel: str, message: str) -> None:
        nonlocal failed
        failed += 1
        if on_error:
            on_error(rel, message)

    base_resolved = base.resolve()
    for entry in _entries(manifest):
        if cancel is not None and cancel.is_set():
            raise InterruptedError
        rel = str(entry.get("path") or "")
        if wanted is not None and rel not in wanted:
            continue
        pure = safe_relative(rel)
        if pure is None:
            fail(rel, "Skipped a path that leaves the archive folder.")
            continue
        if progress:
            progress(rel)
        expected = str(entry.get("sha256") or "").lower()
        size = _size(entry)
        target = base.joinpath(*pure.parts)
        origin = mirror.joinpath(*pure.parts)
        if not target.resolve().is_relative_to(base_resolved) or not origin.resolve().is_relative_to(mirror):
            fail(rel, "Skipped a path that leaves the archive folder.")
            continue
        if not expected:
            fail(rel, "The manifest has no SHA-256 for this file, so it was not restored.")
            continue
        if _matches(target, size, expected, cancel):
            skipped += 1
            continue
        if not _matches(origin, size, expected, cancel):
            fail(rel, "The mirror copy is missing or does not match the manifest, so it was not used.")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + ".restore-partial")
        try:
            shutil.copy2(origin, temp)
            if sha256_file(temp, cancel) != expected:
                temp.unlink(missing_ok=True)
                fail(rel, "The restored copy did not match the manifest, so it was not kept.")
                continue
            os.replace(temp, target)
        except InterruptedError:
            temp.unlink(missing_ok=True)
            raise
        except OSError as exc:
            temp.unlink(missing_ok=True)
            fail(rel, str(exc))
            continue
        restored += 1
        bytes_restored += size
    if wanted is None:
        for name in (MANIFEST_NAME, SUMS_NAME, SIG_NAME, ARCHIVE_PUB):
            if not (base / name).is_file() and (mirror / name).is_file():
                shutil.copy2(mirror / name, base / name)
    return {"restored": restored, "skipped": skipped, "failed": failed, "bytes_restored": bytes_restored, "manifest_source": source}


class RestoreJob(BackgroundJob):
    name = "archive-restore"

    def start_drill(self, base_dir: str, mirror_dir: str, *, background: bool = True) -> dict:
        try:
            check_target(base_dir, mirror_dir)
        except MirrorError as exc:
            raise RestoreError(str(exc)) from exc

        def work() -> dict:
            report = drill(base_dir, mirror_dir, self.data_dir, cancel=self._cancel, progress=lambda rel: self._set(current=rel))
            return {"report": report, "status": "done" if report["ok"] else "drill_failed"}

        return self._launch({"mode": "drill", "mirror": mirror_dir}, self._wrap(work), background)

    def start_restore(self, base_dir: str, mirror_dir: str, paths: list[str] | None = None, *, background: bool = True) -> dict:
        try:
            check_target(base_dir, mirror_dir)
        except MirrorError as exc:
            raise RestoreError(str(exc)) from exc

        def work() -> dict:
            report = restore(
                base_dir,
                mirror_dir,
                paths,
                data_dir=self.data_dir,
                cancel=self._cancel,
                on_error=self._error,
                progress=lambda rel: self._set(current=rel),
            )
            return {"report": report}

        return self._launch({"mode": "restore", "mirror": mirror_dir}, self._wrap(work), background)

    def _wrap(self, work):
        def run() -> dict:
            try:
                return work()
            except (RestoreError, MirrorError) as exc:
                return {"status": "failed", "message": str(exc)}

        return run
