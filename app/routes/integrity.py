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
        item = _require_item(app, item_id)
        try:
            return check_latest(item, fetch=app.state.latest_fetch)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"Could not check the latest release: {exc}") from exc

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
        from app.revisions import baseline_revision, upstream_head

        catalog_items = app.state.catalog.all_items(app.state.custom.items())
        records = app.state.state.snapshot()["items"]
        if body.item_ids:
            selected = []
            for item_id in body.item_ids:
                item = _require_item(app, item_id)
                selected.append(item)
        else:
            selected = []
            for item in catalog_items:
                record = records.get(item["id"]) or {}
                if baseline_revision(item, record):
                    selected.append(item)
        fetch = app.state.checksum_fetch
        token = app.state.tokens.get()
        rows = []
        for item in selected:
            record = app.state.state.snapshot()["items"].get(item["id"]) or {}
            pinned = (record.get("pinned_revision") or item.get("pinned_revision") or "").strip()
            resolved = (record.get("resolved_revision") or "").strip()
            baseline = pinned or resolved
            if not baseline:
                rows.append(
                    {
                        "id": item["id"],
                        "name": item.get("name"),
                        "drift": False,
                        "baseline": "",
                        "upstream_revision": "",
                        "message": "No pinned or archived revision yet.",
                    }
                )
                continue
            upstream = upstream_head(item, fetch, token)
            upstream_sha = (upstream.get("sha") or "").strip()
            if not upstream_sha:
                rows.append(
                    {
                        "id": item["id"],
                        "name": item.get("name"),
                        "drift": False,
                        "baseline": baseline,
                        "pinned_revision": pinned,
                        "resolved_revision": resolved,
                        "upstream_revision": record.get("upstream_revision") or "",
                        "message": upstream.get("error") or "Upstream revision could not be read.",
                    }
                )
                continue
            drifted = upstream_sha != baseline
            app.state.state.update_record(item["id"], upstream_revision=upstream_sha, drift=drifted)
            message = "Upstream moved." if drifted else "Upstream matches the archived revision."
            rows.append(
                {
                    "id": item["id"],
                    "name": item.get("name"),
                    "drift": drifted,
                    "baseline": baseline,
                    "pinned_revision": pinned,
                    "resolved_revision": resolved,
                    "upstream_revision": upstream_sha,
                    "message": message,
                }
            )
        app.state.state.save()
        return {"items": rows, "drifted": sum(1 for row in rows if row.get("drift"))}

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

    @app.post("/api/manifest/export")
    def manifest_export():
        from app.manifest import export_manifest
        from app.signing import SigningUnavailable, sign_archive

        items = app.state.catalog.all_items(app.state.custom.items())
        records = app.state.state.snapshot()["items"]
        try:
            payload = export_manifest(app.state.state.base_dir, items, records)
        except OSError as exc:
            raise HTTPException(400, f"Could not write the archive manifest: {exc}") from exc
        try:
            signing = sign_archive(app.state.state.base_dir, app.state.config.data_dir)
        except SigningUnavailable as exc:
            signing = {"status": "unavailable", "message": str(exc)}
        except OSError as exc:
            signing = {"status": "error", "message": f"Could not sign the manifest: {exc}"}
        return {**payload, "signing": signing}

    @app.get("/api/manifest/key")
    def manifest_key():
        from app.signing import public_key

        found = public_key(app.state.config.data_dir)
        if not found:
            raise HTTPException(404, "No signing key yet. Export a manifest to make one.")
        return found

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
