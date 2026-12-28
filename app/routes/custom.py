"""Adding and editing custom items."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException

from app.api import ALLOWED_METHODS, ALLOWED_TIERS, BatchTextIn, CustomIn, InspectIn, _save_custom
from app.metadata import MetadataError
from app.queue_manager import SpaceRequired


def register(app: FastAPI) -> None:
    @app.post("/api/custom/batch-inspect")
    def batch_inspect(body: BatchTextIn):
        from app.custom_items import inspect_batch_lines

        rows = inspect_batch_lines(body.text, app.state.meta.inspect, app.state.catalog.all_items(app.state.custom.items()))
        return {
            "lines": rows,
            "valid": sum(1 for row in rows if row["status"] == "valid"),
            "duplicate": sum(1 for row in rows if row["status"] == "duplicate"),
            "invalid": sum(1 for row in rows if row["status"] == "invalid"),
        }

    @app.post("/api/custom/batch")
    def batch_save(body: BatchTextIn):
        from app.custom_items import inspect_batch_lines

        known_suites = {int(row["n"]) for row in app.state.catalog.data.get("suites") or []}
        if body.suite not in known_suites:
            raise HTTPException(400, "Choose a suite from the catalog.")
        if body.tier not in ALLOWED_TIERS:
            raise HTTPException(400, "Tier must be core, crown, or opt.")
        from app.categories import CATEGORY_IDS

        if body.category not in CATEGORY_IDS:
            raise HTTPException(400, "Choose a category.")
        rows = inspect_batch_lines(body.text, app.state.meta.inspect, app.state.catalog.all_items(app.state.custom.items()))
        saved = []
        for row in rows:
            if row["status"] != "valid" or not row.get("preview"):
                continue
            preview = row["preview"]
            method = preview.get("method") or "hf_snapshot"
            include = []
            if str(method).startswith("hf") and preview.get("preferred_file"):
                include = [preview["preferred_file"]]
                method = "hf_files"
            elif method == "hf_files":
                method = "hf_snapshot"
            if method not in ALLOWED_METHODS:
                row["status"] = "invalid"
                row["message"] = "That source cannot be queued from batch import."
                continue
            payload = CustomIn(
                name=str(preview.get("name") or "Custom repo"),
                suite=body.suite,
                tier=body.tier,
                method=method,
                src=str(preview.get("src") or ""),
                license=str(preview.get("license") or "Unknown"),
                note=str(preview.get("note") or "Added from batch import."),
                include=include,
                download_url=preview.get("download_url"),
                gated=bool(preview.get("gated")),
                estimated=bool(preview.get("estimated")),
                pack_id=body.pack_id,
                new_pack_title=body.new_pack_title if not saved else None,
                files=list(preview.get("files") or []),
                snapshot_bytes=preview.get("snapshot_bytes"),
                page_url=preview.get("page_url"),
                gb=preview.get("gb"),
                kind=preview.get("kind"),
                category=body.category,
                repo_type=str(preview.get("repo_type") or "model"),
                hardware=preview.get("hardware") if isinstance(preview.get("hardware"), dict) else None,
                source=preview.get("source") if preview.get("source") == "civitai" else None,
                sha256=preview.get("sha256") if preview.get("source") == "civitai" else None,
                file_name=preview.get("file_name") if preview.get("source") == "civitai" else None,
                # The batch preview already listed plain http lines with a warning.
                confirm_plain_http=True,
                queue=False,
            )
            item = _save_custom(app, payload, existing=None)
            saved.append(item)
            row["saved_id"] = item["id"]
        queued = None
        if body.queue and saved:
            try:
                queued = app.state.queue.enqueue([item["id"] for item in saved], confirm_space=body.confirm_space)
            except SpaceRequired as exc:
                raise HTTPException(
                    409,
                    {
                        "message": exc.preflight["message"],
                        "preflight": exc.preflight,
                        "saved_ids": [item["id"] for item in saved],
                    },
                ) from exc
        return {
            "lines": rows,
            "saved": saved,
            "queued": queued,
            "valid": sum(1 for row in rows if row["status"] == "valid"),
            "duplicate": sum(1 for row in rows if row["status"] == "duplicate"),
            "invalid": sum(1 for row in rows if row["status"] == "invalid"),
        }

    @app.post("/api/custom/inspect")
    def inspect(body: InspectIn):
        try:
            return app.state.meta.inspect(body.query)
        except MetadataError as exc:
            raise HTTPException(400, exc.message) from exc

    @app.get("/api/custom")
    def list_custom():
        return {"items": app.state.custom.items(), "packs": app.state.custom.packs()}

    @app.post("/api/custom")
    def create_custom(body: CustomIn):
        item = _save_custom(app, body, existing=None)
        queued = None
        if body.queue:
            try:
                queued = app.state.queue.enqueue([item["id"]], confirm_space=body.confirm_space)
            except SpaceRequired as exc:
                raise HTTPException(409, {"message": exc.preflight["message"], "preflight": exc.preflight, "saved_id": item["id"]}) from exc
        return {"item": item, "queued": queued}

    @app.put("/api/custom/{item_id}")
    def update_custom(item_id: str, body: CustomIn):
        existing = app.state.custom.get(item_id)
        if existing is None:
            raise HTTPException(404, "That custom item is not in custom_items.json.")
        item = _save_custom(app, body, existing=existing)
        return {"item": item}

    @app.delete("/api/custom/{item_id}")
    def delete_custom(item_id: str):
        if app.state.custom.get(item_id) is None:
            raise HTTPException(404, "That custom item is not in custom_items.json.")
        app.state.queue.forget(item_id)
        app.state.custom.delete_item(item_id)
        return {"ok": True}
