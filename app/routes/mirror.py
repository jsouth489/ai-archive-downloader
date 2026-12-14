"""Mirror the archive to a second drive."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from app.mirror import MirrorError, MirrorJob


class MirrorIn(BaseModel):
    target: str


def register(app: FastAPI) -> None:
    from app.autosync import AutoSync, ManifestJob

    app.state.mirror = MirrorJob(app.state.config.data_dir)
    app.state.autosync = AutoSync(
        app.state.state,
        lambda: app.state.catalog.all_items(app.state.custom.items()),
        app.state.mirror,
        app.state.config.data_dir,
    )
    app.state.queue.drain_hooks.append(app.state.autosync.on_queue_drained)
    app.state.manifest_job = ManifestJob(app.state.state, lambda: app.state.catalog.all_items(app.state.custom.items()), app.state.config.data_dir)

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

    @app.get("/api/mirror/status")
    def mirror_schedule_status():
        autosync = getattr(app.state, "autosync", None)
        schedule = autosync.status() if autosync is not None else {}
        return {**app.state.mirror.status(), "schedule": schedule, "next_run": schedule.get("next_run")}

    @app.post("/api/mirror/cancel")
    def cancel_mirror():
        return app.state.mirror.cancel()
