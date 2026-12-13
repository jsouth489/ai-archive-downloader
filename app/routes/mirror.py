"""Mirror the archive to a second drive."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from app.mirror import MirrorError, MirrorJob


class MirrorIn(BaseModel):
    target: str


def register(app: FastAPI) -> None:
    app.state.mirror = MirrorJob(app.state.config.data_dir)

    @app.post("/api/mirror")
    def start_mirror(body: MirrorIn):
        if not app.state.state.chosen:
            raise HTTPException(400, "Choose an archive folder first.")
        try:
            return app.state.mirror.start(app.state.state.base_dir, body.target)
        except MirrorError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/mirror")
    def mirror_status():
        return app.state.mirror.status()

    @app.post("/api/mirror/cancel")
    def cancel_mirror():
        return app.state.mirror.cancel()
