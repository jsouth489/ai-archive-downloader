"""Per-item details: commands, folders, logs and manual checks."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException

from app.api import ManualIn, _open_path, _require_item
from app.commands import display_command
from app.paths import join_path
from app.util import license_group


def register(app: FastAPI) -> None:
    @app.get("/api/items/{item_id}/command")
    def command(item_id: str):
        item = dict(_require_item(app, item_id))
        record = app.state.state.snapshot()["items"].get(item_id) or {}
        if record.get("pinned_revision"):
            item["pinned_revision"] = record["pinned_revision"]
        return {"command": display_command(item, app.state.state.base_dir), "id": item_id}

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

    @app.get("/api/items/{item_id}/logs")
    def logs(item_id: str):
        _require_item(app, item_id)
        return {"lines": app.state.queue.logs(item_id)}

    @app.get("/api/manual")
    def manual():
        checks = app.state.state.snapshot()["manual_checks"]
        rows = []
        for item in app.state.catalog.items.values():
            if item.get("method") != "manual":
                continue
            rows.append({**item, "checked": bool(checks.get(item["id"])), "license_group": license_group(item["license"])})
        return {"items": rows}

    @app.post("/api/manual/{item_id}")
    def set_manual(item_id: str, body: ManualIn):
        item = _require_item(app, item_id)
        if item.get("method") != "manual":
            raise HTTPException(400, "That item is downloaded by the queue, not checked off by hand.")
        app.state.state.set_manual(item_id, body.checked)
        return {"ok": True, "checked": body.checked}
