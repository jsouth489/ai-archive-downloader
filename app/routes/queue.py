"""Queueing and controlling downloads."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException

from app.api import OnNasIn, QueueIn, ReorderIn
from app.queue_manager import QueueError, SpaceRequired


def register(app: FastAPI) -> None:
    @app.post("/api/queue")
    def queue_items(body: QueueIn):
        ids = list(body.item_ids)
        if body.pack_id:
            try:
                ids.extend(app.state.queue.resolve_pack(body.pack_id))
            except QueueError as exc:
                raise HTTPException(404, exc.message) from exc
        if not ids:
            raise HTTPException(400, "Choose an item or a pack to queue.")
        try:
            return app.state.queue.enqueue(ids, confirm_space=body.confirm_space, force=body.force)
        except SpaceRequired as exc:
            raise HTTPException(409, {"message": exc.preflight["message"], "preflight": exc.preflight}) from exc
        except QueueError as exc:
            raise HTTPException(400, exc.message) from exc

    @app.post("/api/queue/pause-all")
    def pause_all():
        app.state.queue.pause_all()
        return {"ok": True}

    @app.post("/api/queue/resume-all")
    def resume_all():
        app.state.queue.resume_all()
        return {"ok": True}

    @app.post("/api/queue/reorder")
    def reorder(body: ReorderIn):
        try:
            order = app.state.queue.reorder(body.id, body.direction)
        except QueueError as exc:
            raise HTTPException(400, exc.message) from exc
        return {"queue": order}

    @app.post("/api/items/{item_id}/pause")
    def pause_item(item_id: str):
        app.state.queue.pause(item_id)
        return {"ok": True}

    @app.post("/api/items/{item_id}/resume")
    def resume_item(item_id: str):
        app.state.queue.resume(item_id)
        return {"ok": True}

    @app.post("/api/items/{item_id}/cancel")
    def cancel_item(item_id: str):
        app.state.queue.cancel(item_id)
        return {"ok": True}

    @app.post("/api/items/{item_id}/retry")
    def retry_item(item_id: str):
        app.state.queue.retry(item_id)
        return {"ok": True}

    @app.post("/api/items/{item_id}/relock")
    def relock_item(item_id: str):
        try:
            app.state.queue.relock(item_id)
        except QueueError as exc:
            raise HTTPException(404 if exc.message == "Unknown item." else 400, exc.message) from exc
        return {"ok": True}

    @app.post("/api/items/{item_id}/on-nas")
    def on_nas(item_id: str, body: OnNasIn):
        try:
            app.state.queue.mark_on_nas(item_id, body.enabled)
        except QueueError as exc:
            raise HTTPException(400, exc.message) from exc
        return {"ok": True}
