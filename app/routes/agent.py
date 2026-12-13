"""The one endpoint a local AI agent may call: queue catalog items for download."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException

from app.api import AgentQueueIn
from app.queue_manager import QueueError, SpaceRequired


def register(app: FastAPI) -> None:
    @app.post("/api/agent/queue")
    def agent_queue(body: AgentQueueIn):
        if not app.state.agent.enabled():
            raise HTTPException(403, "Agent queueing is off. Turn it on in Settings to let an AI agent queue downloads.")
        ids = [str(item_id).strip() for item_id in body.item_ids if str(item_id).strip()]
        if not ids:
            raise HTTPException(400, "Name at least one item id.")
        try:
            result = app.state.queue.enqueue(ids, confirm_space=body.confirm_space)
        except SpaceRequired as exc:
            raise HTTPException(409, {"message": exc.preflight["message"], "preflight": exc.preflight}) from exc
        except QueueError as exc:
            raise HTTPException(400, exc.message) from exc
        for item_id in result.get("queued") or []:
            app.state.queue.note(item_id, "Queued by an AI agent through the MCP server.")
        return result
