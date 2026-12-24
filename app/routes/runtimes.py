"""Hand archived models to Ollama, LM Studio or llama.cpp."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.llama_serve import ServeError
from app.runtimes import HandoffError


class HandoffIn(BaseModel):
    item_id: str
    file: str = Field(min_length=1, max_length=1000)
    target: str
    name: str | None = Field(default=None, max_length=120)


def register(app: FastAPI) -> None:
    @app.get("/api/runtimes")
    def runtimes():
        items = app.state.catalog.all_items(app.state.custom.items())
        records = app.state.state.snapshot()["items"]
        return app.state.runtimes.list(items, records)

    @app.post("/api/runtimes/handoff")
    def handoff(body: HandoffIn):
        item = app.state.catalog.get(body.item_id, app.state.custom.items())
        if item is None:
            raise HTTPException(404, "Unknown item.")
        try:
            result = app.state.runtimes.handoff(item, body.file, body.target, body.name)
        except HandoffError as exc:
            raise HTTPException(400, exc.message) from exc
        if result.get("ran") and item.get("id"):
            try:
                app.state.queue.note(item["id"], f"Handed to {body.target}: {result.get('message')}")
            except Exception:  # noqa: BLE001, S110 - the log line is a nicety
                pass
        return result

    @app.get("/api/runtimes/server")
    def server_status():
        return app.state.llama_serve.status()

    @app.post("/api/runtimes/server/start")
    def server_start(body: HandoffIn):
        item = app.state.catalog.get(body.item_id, app.state.custom.items())
        if item is None:
            raise HTTPException(404, "Unknown item.")
        try:
            return app.state.llama_serve.start(item, body.file)
        except ServeError as exc:
            raise HTTPException(400, exc.message) from exc

    @app.post("/api/runtimes/server/stop")
    def server_stop():
        return app.state.llama_serve.stop()
