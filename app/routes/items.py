"""Per-item details: commands, folders, logs and manual checks."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from app.api import CaptureIn, ItemMetaIn, ManualIn, UrlOverrideIn, _open_path, _require_item
from app.commands import SHELLS, default_shell, display_command
from app.installer_fetch import InstallerFetchError, check_item, guided_for, links_for
from app.paths import join_path
from app.queue_manager import QueueError
from app.toolchain import FOLDER_CAPTURE_IDS, CaptureError, capture, url_override_problem
from app.util import license_group


class DeleteFilesIn(BaseModel):
    confirm: bool | str = False


CAPTURE_KEYS = ("captured_relpath", "captured_sha256", "captured_bytes", "captured_files", "url_override", "installer_sources")


def register(app: FastAPI) -> None:
    @app.get("/api/items/{item_id}/command")
    def command(item_id: str, shell: str | None = None):
        item = dict(_require_item(app, item_id))
        record = app.state.state.snapshot()["items"].get(item_id) or {}
        if record.get("pinned_revision"):
            item["pinned_revision"] = record["pinned_revision"]
        chosen = shell if shell in SHELLS else default_shell()
        return {"command": display_command(item, app.state.state.base_dir, chosen), "id": item_id, "shell": chosen}

    @app.get("/api/items/{item_id}/folder")
    def folder(item_id: str):
        item = _require_item(app, item_id)
        rel = item.get("relpath")
        if not rel:
            return {"path": app.state.state.base_dir, "relative": ""}
        return {"path": join_path(app.state.state.base_dir, rel), "relative": rel}

    @app.post("/api/items/{item_id}/open-folder")
    def open_folder(item_id: str):
        info = folder(item_id)
        ok, detail = _open_path(info["path"])
        return {"ok": ok, "path": info["path"], "detail": detail}

    @app.patch("/api/items/{item_id}/meta")
    def item_meta(item_id: str, body: ItemMetaIn):
        from app.item_meta import MetaError, clean_note, clean_tags

        _require_item(app, item_id)
        fields = {}
        try:
            if body.note is not None:
                fields["user_note"] = clean_note(body.note) or None
            if body.tags is not None:
                fields["user_tags"] = clean_tags(body.tags) or None
        except MetaError as exc:
            raise HTTPException(400, str(exc)) from exc
        if fields:
            app.state.state.update_record(item_id, **fields)
            app.state.state.save()
        record = app.state.state.record(item_id)
        return {"id": item_id, "user_note": record.get("user_note") or "", "user_tags": list(record.get("user_tags") or [])}

    @app.get("/api/items/{item_id}/space")
    def item_space_route(item_id: str):
        from app.item_files import item_space

        item = _require_item(app, item_id)
        space = item_space(app.state.state.base_dir, item)
        if space.get("exists"):
            app.state.state.update_record(item_id, disk_bytes=space.get("bytes"))
            app.state.state.save()
        return {"id": item_id, **space}

    @app.get("/api/items/{item_id}/delete-preview")
    def delete_preview_route(item_id: str):
        from app.item_files import delete_preview

        item = _require_item(app, item_id)
        return delete_preview(app.state.state.base_dir, item)

    @app.post("/api/items/{item_id}/delete-files")
    def delete_files(item_id: str, body: DeleteFilesIn):
        _require_item(app, item_id)
        confirmed = body.confirm is True or body.confirm == item_id or str(body.confirm).lower() == "true"
        if not confirmed:
            raise HTTPException(400, "Confirm delete to remove this item's files. Deleting files cannot be undone.")
        try:
            result = app.state.queue.delete_files(item_id)
        except QueueError as exc:
            raise HTTPException(400, exc.message) from exc
        return {"id": item_id, **result}

    @app.get("/api/items/{item_id}/logs")
    def logs(item_id: str):
        _require_item(app, item_id)
        return {"lines": app.state.queue.logs(item_id)}

    @app.get("/api/manual")
    def manual():
        snapshot = app.state.state.snapshot()
        checks = snapshot["manual_checks"]
        records = snapshot["items"]
        rows = []
        for item in app.state.catalog.items.values():
            if item.get("method") != "manual":
                continue
            record = records.get(item["id"]) or {}
            capture_fields = {key: record.get(key) for key in CAPTURE_KEYS if record.get(key) is not None}
            links = [] if item["id"] in FOLDER_CAPTURE_IDS else links_for(item, record)
            checked = bool(checks.get(item["id"]))
            guided = guided_for(item["id"])
            rows.append({
                **item,
                **capture_fields,
                "fetch_links": links,
                "checked": checked,
                "license_group": license_group(item["license"]),
                "guided": guided,
                "latest_checked_at": record.get("latest_checked_at") or record.get("last_checked") or "",
                "latest_updated_at": record.get("latest_updated_at") or record.get("last_updated") or "",
                "last_checked": record.get("last_checked") or record.get("latest_checked_at") or "",
                "last_updated": record.get("last_updated") or record.get("latest_updated_at") or "",
                "latest_version": record.get("latest_version") or "",
                "latest_size": record.get("latest_size"),
                "latest_download_url": record.get("latest_download_url") or "",
            })
        return {"items": rows}

    @app.post("/api/items/{item_id}/capture")
    def capture_item(item_id: str, body: CaptureIn):
        item = _require_item(app, item_id)
        try:
            fields = capture(item, body.path, app.state.state.base_dir)
        except CaptureError as exc:
            raise HTTPException(400, str(exc)) from exc
        app.state.state.update_record(item_id, **fields)
        app.state.state.save()
        return {"ok": True, **fields}

    @app.post("/api/items/{item_id}/fetch-installer")
    def fetch_installer(item_id: str):
        """Download a manual installer that has a fixed vendor link into 10-glue/installers."""
        from app.dedupe import JobBusy

        item = _require_item(app, item_id)
        if not app.state.state.writable:
            raise HTTPException(409, f"{app.state.state.hold_reason()}, so nothing was downloaded.")
        try:
            urls = check_item(item, app.state.state.record(item_id))
        except InstallerFetchError as exc:
            raise HTTPException(400, str(exc)) from exc

        def done(target_id: str, fields: dict) -> None:
            app.state.state.update_record(target_id, **fields)
            app.state.state.save()
            app.state.queue.note(target_id, f"Downloaded {fields['captured_files']} installer file(s) into the archive.")

        try:
            return app.state.installer_fetch.start(item, urls, app.state.state.base_dir, done, opener=app.state.installer_opener)
        except JobBusy as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/installers/fetch/status")
    def fetch_installer_status():
        return app.state.installer_fetch.status()

    @app.post("/api/installers/fetch/cancel")
    def fetch_installer_cancel():
        return app.state.installer_fetch.cancel()

    @app.post("/api/items/{item_id}/url-override")
    def set_url_override(item_id: str, body: UrlOverrideIn):
        item = _require_item(app, item_id)
        if item.get("method") != "manual":
            raise HTTPException(400, "Only manual installs take a saved download address.")
        problem = url_override_problem(body.url)
        if problem:
            raise HTTPException(400, problem)
        app.state.state.update_record(item_id, url_override=(body.url or "").strip() or None)
        app.state.state.save()
        return {"ok": True, "url_override": (body.url or "").strip() or None}

    @app.post("/api/manual/{item_id}")
    def set_manual(item_id: str, body: ManualIn):
        item = _require_item(app, item_id)
        if item.get("method") != "manual":
            raise HTTPException(400, "That item is downloaded by the queue, not checked off by hand.")
        app.state.state.set_manual(item_id, body.checked)
        return {"ok": True, "checked": body.checked}
