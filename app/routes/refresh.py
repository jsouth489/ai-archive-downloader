"""Manual Update, daily auto refresh, drill, compliance pack and hardware detect."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from app.auto_refresh import parse_hhmm
from app.compliance import ComplianceError, export_pack
from app.dedupe import JobBusy
from app.drill import run_drill
from app.editions import LicenseError, require_feature
from app.fit_advisor import advise_plan, detect_hardware
from app.queue_manager import QueueError


class RefreshIn(BaseModel):
    download: bool = True
    confirm_space: bool = False


def register(app: FastAPI) -> None:
    @app.get("/api/refresh")
    def refresh_status():
        return {"refresh": app.state.repo_refresh.status(), "auto": app.state.auto_refresh.status()}

    @app.post("/api/refresh")
    def refresh_start(body: RefreshIn | None = None):
        body = body or RefreshIn()
        try:
            return app.state.repo_refresh.start(download=body.download, confirm_space=body.confirm_space)
        except JobBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        except QueueError as exc:
            raise HTTPException(400, exc.message) from exc

    @app.post("/api/refresh/cancel")
    def refresh_cancel():
        return app.state.repo_refresh.cancel()

    @app.post("/api/auto-refresh/run")
    def auto_refresh_run():
        return app.state.auto_refresh.run_once(reason="manual")

    @app.get("/api/hardware")
    def hardware():
        detected = detect_hardware(app.state.state.base_dir if app.state.state.chosen else None)
        items = app.state.catalog.all_items(app.state.custom.items())
        records = app.state.state.snapshot()["items"]
        detected["fits"] = advise_plan(
            items,
            records,
            detected.get("ram_gb"),
            detected.get("vram_gb"),
            detected.get("free_gb"),
            bool(detected.get("unified_memory")),
        )
        return detected

    @app.post("/api/compliance/export")
    def compliance_export():
        try:
            require_feature(app.state.edition, "compliance_export", app.state.state.settings())
        except LicenseError as exc:
            raise HTTPException(403, str(exc)) from exc
        if not app.state.state.chosen:
            raise HTTPException(409, "Choose an archive folder first.")
        if not app.state.state.writable:
            raise HTTPException(409, f"{app.state.state.hold_reason()}, so nothing was written.")
        items = app.state.catalog.all_items(app.state.custom.items())
        records = app.state.state.snapshot()["items"]
        try:
            return export_pack(app.state.state.base_dir, app.state.config.data_dir, items, records)
        except ComplianceError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/drill")
    def drill():
        try:
            require_feature(app.state.edition, "airgap_drill_automation", app.state.state.settings())
        except LicenseError as exc:
            raise HTTPException(403, str(exc)) from exc
        if not app.state.state.chosen:
            raise HTTPException(409, "Choose an archive folder first.")
        try:
            return run_drill(app.state.state.base_dir, app.state.config.data_dir)
        except FileNotFoundError as exc:
            raise HTTPException(400, str(exc)) from exc


def validate_auto_refresh_time(value: str) -> str:
    try:
        parse_hhmm(value)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return value.strip()
