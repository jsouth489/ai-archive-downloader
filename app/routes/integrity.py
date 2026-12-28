"""Checksums, hash files, pinned revisions and the offline manifest."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException

from app.api import ApplyUpdateIn, DriftIn, HashIn, PinIn, _checksum, _hash_folder, _require_item
from app.hashing import generate_sums, verify_sums
from app.latest import check_latest
from app.queue_manager import QueueError


def register(app: FastAPI) -> None:
    @app.get("/api/packs")
    def packs(category: str | None = None, suite: str | None = None, tier: str | None = None, maker: str | None = None):
        from app.categories import matches_maker

        rows = app.state.queue.snapshot()["packs"]
        items = {item["id"]: item for item in app.state.catalog.all_items(app.state.custom.items())}
        selected = []
        for pack in rows:
            members = [items[item_id] for item_id in pack.get("item_ids") or [] if item_id in items]
            if maker and maker not in {"all", ""} and not any(matches_maker(item, maker) for item in members):
                continue
            if category and category not in {"all", ""}:
                if category == "custom":
                    if not any(item.get("custom") for item in members):
                        continue
                elif not any(item.get("category") == category for item in members):
                    continue
            if suite and suite not in {"all", ""} and str(pack.get("suite") or "") != str(suite):
                continue
            if tier and tier not in {"all", ""} and not any(item.get("tier") == tier for item in members):
                continue
            selected.append(pack)
        return {"packs": selected}

    @app.post("/api/packs/{pack_id}/checksums")
    def pack_checksums(pack_id: str, compute_local: bool = False):
        try:
            ids = app.state.queue.resolve_pack(pack_id)
        except QueueError as exc:
            raise HTTPException(404, exc.message) from exc
        rows = []
        for item_id in ids:
            item = _require_item(app, item_id)
            rows.append(_checksum(app, item, compute_local))
        return {"pack_id": pack_id, "items": rows}

    @app.post("/api/items/{item_id}/checksum")
    def item_checksum(item_id: str, compute_local: bool = False):
        item = _require_item(app, item_id)
        return _checksum(app, item, compute_local)

    @app.post("/api/items/{item_id}/check-latest")
    def check_item_latest(item_id: str):
        from datetime import UTC, datetime

        item = _require_item(app, item_id)
        fetch = app.state.latest_fetch or app.state.checksum_fetch
        try:
            result = check_latest(item, fetch=fetch, token=app.state.tokens.get())
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"Could not check the latest release: {exc}") from exc
        checked = datetime.now(UTC).replace(microsecond=0).isoformat()
        updated = result.get("last_updated") or result.get("updated_at") or ""
        result["id"] = item_id
        result["last_checked"] = checked
        result["latest_checked_at"] = checked
        result["latest_updated_at"] = updated
        fields = {
            "last_checked": checked,
            "last_updated": updated,
            "latest_checked_at": checked,
            "latest_updated_at": updated,
            "latest_version": result.get("version") or "",
            "latest_size": result.get("size"),
            "latest_message": result.get("message") or "",
            "latest_download_url": result.get("download_url") or "",
        }
        app.state.state.update_record(item_id, **fields)
        app.state.state.save()
        return result

    @app.post("/api/hash/generate")
    def hash_generate(body: HashIn):
        folder = _hash_folder(app, body.path)
        try:
            return generate_sums(Path(folder), Path(app.state.state.base_dir))
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(400, f"Could not hash that folder: {exc}") from exc

    @app.post("/api/hash/verify")
    def hash_verify(body: HashIn):
        folder = _hash_folder(app, body.path)
        try:
            return verify_sums(Path(folder))
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(400, f"Could not verify that folder: {exc}") from exc

    @app.post("/api/items/{item_id}/pin-revision")
    def pin_revision(item_id: str, body: PinIn):
        from app.revisions import is_revision

        _require_item(app, item_id)
        record = app.state.state.snapshot()["items"].get(item_id) or {}
        if body.pinned:
            revision = (body.revision or "").strip() or (record.get("resolved_revision") or "").strip()
            if not is_revision(revision):
                raise HTTPException(400, "Provide a commit SHA or image digest to pin, or download the item first so a resolved SHA is recorded.")
            app.state.state.update_record(item_id, pinned_revision=revision, drift=False)
        else:
            app.state.state.update_record(item_id, pinned_revision=None, drift=False)
        app.state.state.save()
        saved = app.state.state.snapshot()["items"].get(item_id) or {}
        return {
            "id": item_id,
            "pinned_revision": saved.get("pinned_revision") or "",
            "resolved_revision": saved.get("resolved_revision") or "",
            "drift": bool(saved.get("drift")),
        }

    @app.post("/api/revisions/check-drift")
    def check_drift(body: DriftIn):
        items = [_require_item(app, item_id) for item_id in body.item_ids] if body.item_ids else None
        result = app.state.drift.check(items)
        for row in result["items"]:
            row.pop("unreadable", None)
        return result

    @app.get("/api/drift-watch")
    def drift_watch_status():
        return app.state.drift.status()

    @app.get("/api/scrub/status")
    def scrub_status():
        return app.state.scrub.status()

    @app.post("/api/scrub/run")
    def scrub_run(max_files: int = 25):
        return app.state.scrub.run_batch(max(1, min(int(max_files), 500)))

    @app.get("/api/parity/status")
    def parity_status(path: str = ""):
        from app.parity import ParityError

        try:
            return app.state.parity.status(path)
        except ParityError as exc:
            raise HTTPException(exc.status, exc.message) from exc

    @app.post("/api/parity/build")
    def parity_build(body: HashIn):
        from app.parity import ParityError

        try:
            return app.state.parity.build(body.path)
        except ParityError as exc:
            raise HTTPException(exc.status, exc.message) from exc
        except OSError as exc:
            raise HTTPException(400, f"Could not build repair files: {exc}") from exc

    @app.post("/api/parity/repair")
    def parity_repair(body: HashIn):
        from app.parity import ParityError

        try:
            return app.state.parity.repair(body.path)
        except ParityError as exc:
            raise HTTPException(exc.status, exc.message) from exc
        except OSError as exc:
            raise HTTPException(400, f"Could not repair that file: {exc}") from exc

    @app.post("/api/drift-watch/run")
    def drift_watch_run():
        return app.state.drift.run_once()

    def _diff(item_id: str) -> dict:
        from app.upstream_diff import DiffError, diff_item

        item = _require_item(app, item_id)
        record = app.state.state.record(item_id)
        try:
            result = diff_item(item, record, app.state.state.base_dir, app.state.checksum_fetch, app.state.tokens.get())
        except DiffError as exc:
            raise HTTPException(400, str(exc)) from exc
        baseline = result["baseline_revision"]
        app.state.state.update_record(item_id, upstream_revision=result["latest_revision"], drift=bool(baseline) and baseline != result["latest_revision"])
        return result

    @app.post("/api/items/{item_id}/diff")
    def upstream_diff(item_id: str):
        return _diff(item_id)

    @app.post("/api/items/{item_id}/prune")
    def prune(item_id: str, body: dict):
        """Delete files that upstream removed, as a fresh diff lists them. Nothing else."""
        from app.item_files import ItemFilesError, prune_files

        paths = body.get("paths") if isinstance(body, dict) else None
        if not isinstance(paths, list) or not paths or len(paths) > 10000 or not all(isinstance(p, str) for p in paths):
            raise HTTPException(400, "List the files to delete.")
        if not app.state.state.writable:
            raise HTTPException(409, f"{app.state.state.hold_reason()}, so nothing was deleted.")
        item = _require_item(app, item_id)
        if item.get("method") == "git":
            raise HTTPException(400, "Git repos track their own files. Run git pull in the folder instead.")
        result = _diff(item_id)
        allowed = {str(row.get("path") or "") for row in result.get("removed") or []}
        try:
            done = prune_files(app.state.state.base_dir, item, paths, allowed)
        except ItemFilesError as exc:
            raise HTTPException(400, str(exc)) from exc
        app.state.queue.note(item_id, f"Pruned {done['removed']} file(s) that upstream removed.")
        return {"id": item_id, **done}

    @app.post("/api/items/{item_id}/apply-update")
    def apply_update(item_id: str, body: ApplyUpdateIn):
        from app.queue_manager import SpaceRequired
        from app.upstream_diff import update_plan

        result = _diff(item_id)
        if body.revision != result["latest_revision"]:
            raise HTTPException(409, "Upstream moved again since you looked. Review the changes again before updating.")
        try:
            queued = app.state.queue.apply_update(item_id, update_plan(result), confirm_space=body.confirm_space)
        except SpaceRequired as exc:
            raise HTTPException(409, {"message": exc.preflight.get("message"), "preflight": exc.preflight}) from exc
        except QueueError as exc:
            raise HTTPException(400, exc.message) from exc
        return {**queued, "diff": result}

    @app.post("/api/manifest/export/start")
    def manifest_export_start(full: bool = False):
        from app.dedupe import JobBusy

        try:
            return app.state.manifest_job.start(full=full)
        except JobBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(400, f"Could not read the archive folder: {exc}") from exc

    @app.get("/api/manifest/export/status")
    def manifest_export_status():
        return app.state.manifest_job.status()

    @app.post("/api/manifest/export/cancel")
    def manifest_export_cancel():
        return app.state.manifest_job.cancel()

    @app.get("/api/lookup/sha256/{digest}")
    def lookup_sha256(digest: str):
        from app.autosync import HASH_CACHE_NAME
        from app.dedupe import MANIFEST_NAME
        from app.hash_lookup import lookup

        base = app.state.state.base_dir
        try:
            return lookup(
                digest,
                base,
                app.state.catalog.all_items(app.state.custom.items()),
                Path(base) / MANIFEST_NAME,
                Path(app.state.config.data_dir) / HASH_CACHE_NAME,
                app.state.checksums.data,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/manifest/file")
    def manifest_file():
        from fastapi.responses import FileResponse

        from app.manifest import MANIFEST_NAME
        from app.paths import join_path

        path = Path(join_path(app.state.state.base_dir, MANIFEST_NAME))
        if not path.is_file():
            raise HTTPException(404, "No manifest yet. Export one first.")
        return FileResponse(path, media_type="application/json", filename=MANIFEST_NAME)

    @app.post("/api/manifest/export")
    def manifest_export():
        from app.autosync import export_and_sign

        items = app.state.catalog.all_items(app.state.custom.items())
        try:
            return export_and_sign(app.state.state, items, app.state.config.data_dir)
        except OSError as exc:
            raise HTTPException(400, f"Could not write the archive manifest: {exc}") from exc

    @app.get("/api/manifest/key")
    def manifest_key():
        from app.signing import public_key

        found = public_key(app.state.config.data_dir)
        if not found:
            raise HTTPException(404, "No signing key yet. Export a manifest to make one.")
        return found

    @app.post("/api/manifest/smoke")
    def manifest_smoke():
        from app.smoke import run_smoke

        try:
            return run_smoke(app.state.state.base_dir, app.state.config.data_dir)
        except FileNotFoundError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/manifest/verify")
    def manifest_verify():
        from app.manifest import verify_manifest
        from app.signing import verify_signature

        try:
            result = verify_manifest(app.state.state.base_dir)
            result["signature"] = verify_signature(app.state.state.base_dir, app.state.config.data_dir)
            if result["signature"]["status"] == "invalid":
                result["ok"] = False
            return result
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(400, f"Could not verify the archive manifest: {exc}") from exc
