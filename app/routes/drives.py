"""Build a preloaded drive from the archive, and check which items may go on one."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.drive_builder import DriveError, DriveJob, redistribution_report
from app.manifest import MANIFEST_NAME


class DriveIn(BaseModel):
    target: str
    item_ids: list[str] = Field(default_factory=list, max_length=5000)
    allow_restricted: bool = False


def register(app: FastAPI) -> None:
    if getattr(app.state, "drives", None) is None:
        app.state.drives = DriveJob(app.state.config.data_dir)

    def _items() -> list[dict]:
        return app.state.catalog.all_items(app.state.custom.items())

    @app.get("/api/drives/redistribution")
    def redistribution():
        manifest = None
        path = Path(app.state.state.base_dir) / MANIFEST_NAME
        if app.state.state.chosen and path.is_file():
            try:
                manifest = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                manifest = None
        rows = redistribution_report(_items(), app.state.state.snapshot()["items"], manifest)
        return {
            "items": rows,
            "allowed": sum(1 for row in rows if row["allowed"]),
            "blocked": sum(1 for row in rows if not row["allowed"]),
            "from_manifest": manifest is not None,
            "note": "This reads each item's license label only. It is not legal advice. Read each license before passing a drive on.",
        }

    @app.post("/api/drives/build")
    def build_drive(body: DriveIn):
        if not app.state.state.chosen:
            raise HTTPException(400, "Choose an archive folder first.")
        try:
            return app.state.drives.start(
                app.state.state.base_dir,
                body.target,
                _items(),
                app.state.state.snapshot()["items"],
                item_ids=[str(i).strip() for i in body.item_ids if str(i).strip()] or None,
                allow_restricted=body.allow_restricted,
            )
        except DriveError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/drives/build")
    def drive_status():
        return app.state.drives.status()

    @app.post("/api/drives/build/cancel")
    def cancel_drive():
        return app.state.drives.cancel()
