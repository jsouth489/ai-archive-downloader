"""Proof of what the archive holds: pickle scans, the AI bill of materials and attestations."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from app.aibom import bom_status, export_bom, verify_bom
from app.attest import attestation_status, export_attestations, verify_attestations
from app.catalog import item_status
from app.pickle_scan import scan_item, worst
from app.risk import item_risk


class ExportIn(BaseModel):
    compute_missing: bool = True


class VerifyIn(BaseModel):
    check_files: bool = False


def _all(app: FastAPI) -> tuple[list[dict], dict]:
    items = app.state.catalog.all_items(app.state.custom.items())
    records = app.state.state.snapshot()["items"]
    return items, records


def _require_folder(app: FastAPI) -> str:
    state = app.state.state
    if getattr(state, "chosen", True) is False:
        raise HTTPException(409, "Choose an archive folder first.")
    return state.base_dir


def register(app: FastAPI) -> None:
    @app.post("/api/items/{item_id}/scan")
    def scan_one(item_id: str):
        item = app.state.catalog.get(item_id, app.state.custom.items())
        if item is None:
            raise HTTPException(404, "Unknown item.")
        base = _require_folder(app)
        result = scan_item(item, base)
        if result["verdict"] != "none":
            app.state.state.update_record(
                item_id,
                pickle_scan=result["verdict"],
                pickle_scan_detail=result["summary"][:400],
                pickle_scanned_at=result["scanned_at"],
            )
            app.state.state.save()
        return {"id": item_id, **result}

    @app.get("/api/pickle-scan")
    def scan_summary():
        items, records = _all(app)
        rows = []
        counts: dict[str, int] = {}
        for item in items:
            record = records.get(item["id"]) or {}
            risk = item_risk(item, record)
            verdict = record.get("pickle_scan") or ""
            if not verdict and not risk["pickle"]:
                continue
            label = verdict or "not_scanned"
            counts[label] = counts.get(label, 0) + 1
            rows.append(
                {
                    "id": item["id"],
                    "name": item.get("name") or item["id"],
                    "status": item_status(item, record),
                    "verdict": label,
                    "detail": record.get("pickle_scan_detail") or "",
                    "scanned_at": record.get("pickle_scanned_at") or "",
                }
            )
        scanned = [row["verdict"] for row in rows if row["verdict"] != "not_scanned"]
        return {"verdict": worst(scanned), "counts": counts, "items": rows}

    @app.get("/api/bom")
    def bom_get():
        return bom_status(app.state.state.base_dir)

    @app.post("/api/bom/export")
    def bom_export(body: ExportIn | None = None):
        base = _require_folder(app)
        items, records = _all(app)
        try:
            return export_bom(base, items, records, app.state.config.data_dir, compute_missing=(body or ExportIn()).compute_missing)
        except OSError as exc:
            raise HTTPException(500, f"The bill of materials could not be written: {exc}") from exc

    @app.post("/api/bom/verify")
    def bom_verify():
        return verify_bom(app.state.state.base_dir, app.state.config.data_dir)

    @app.get("/api/attestations")
    def attest_get():
        return attestation_status(app.state.state.base_dir)

    @app.post("/api/attestations/export")
    def attest_export():
        base = _require_folder(app)
        items, records = _all(app)
        try:
            return export_attestations(base, items, records, app.state.config.data_dir)
        except OSError as exc:
            raise HTTPException(500, f"The attestations could not be written: {exc}") from exc

    @app.post("/api/attestations/verify")
    def attest_verify(body: VerifyIn | None = None):
        return verify_attestations(app.state.state.base_dir, app.state.config.data_dir, check_files=(body or VerifyIn()).check_files)
