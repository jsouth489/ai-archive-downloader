"""Storage tools: duplicate linking, the mirror restore drill, and transfer packs."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.dedupe import DedupeJob, JobBusy
from app.restore import RestoreError, RestoreJob
from app.transfer import TransferError, TransferJob


class DedupeScanIn(BaseModel):
    min_mb: float = Field(default=1.0, ge=0, le=1_000_000)


class DedupeApplyIn(BaseModel):
    sha256: list[str] | None = None


class MirrorDirIn(BaseModel):
    mirror_dir: str
    paths: list[str] | None = None


class TransferPackIn(BaseModel):
    out_dir: str
    chunk_gb: float = Field(default=4.0, ge=0.001, le=100_000)
    item_ids: list[str] | None = None


class TransferVerifyIn(BaseModel):
    in_dir: str


def register(app: FastAPI) -> None:
    if not hasattr(app.state, "dedupe"):
        app.state.dedupe = DedupeJob(app.state.config.data_dir)
    if not hasattr(app.state, "restore"):
        app.state.restore = RestoreJob(app.state.config.data_dir)
    if not hasattr(app.state, "transfer"):
        app.state.transfer = TransferJob(app.state.config.data_dir)

    def base_dir() -> str:
        if not app.state.state.chosen:
            raise HTTPException(400, "Choose an archive folder first.")
        return app.state.state.base_dir

    @app.get("/api/archive-space")
    def archive_space():
        return app.state.archive_space.status(base_dir())

    @app.post("/api/archive-space/refresh")
    def archive_space_refresh():
        return app.state.archive_space.refresh(base_dir())

    @app.get("/api/storage/usage")
    def storage_usage():
        from app.item_files import archive_usage

        if not app.state.state.chosen:
            return {"path": "", "used_bytes": 0, "files": 0, "free_bytes": None, "measured": True, "chosen": False}
        usage = archive_usage(app.state.state.base_dir)
        free = app.state.queue.disk.free_bytes(app.state.state.base_dir)
        if free is not None:
            usage["free_bytes"] = free
        return usage

    @app.post("/api/dedupe/scan")
    def dedupe_scan(body: DedupeScanIn | None = None):
        body = body or DedupeScanIn()
        try:
            return app.state.dedupe.start_scan(base_dir(), min_size=int(body.min_mb * 1024 * 1024))
        except JobBusy as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/dedupe/apply")
    def dedupe_apply(body: DedupeApplyIn | None = None):
        body = body or DedupeApplyIn()
        job = app.state.dedupe
        groups = None
        if body.sha256 is not None:
            if not job.last_scan:
                raise HTTPException(400, "Scan for duplicates first, then apply the result.")
            wanted = {digest.lower() for digest in body.sha256}
            groups = [group for group in job.last_scan["groups"] if group["sha256"] in wanted]
        try:
            return job.start_apply(base_dir(), groups)
        except JobBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/dedupe")
    def dedupe_status():
        return app.state.dedupe.status()

    @app.post("/api/dedupe/cancel")
    def dedupe_cancel():
        return app.state.dedupe.cancel()

    @app.post("/api/restore/drill")
    def restore_drill(body: MirrorDirIn):
        try:
            return app.state.restore.start_drill(base_dir(), body.mirror_dir)
        except JobBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        except RestoreError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/restore/run")
    def restore_run(body: MirrorDirIn):
        try:
            return app.state.restore.start_restore(base_dir(), body.mirror_dir, body.paths)
        except JobBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        except RestoreError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/restore")
    def restore_status():
        return app.state.restore.status()

    @app.post("/api/restore/cancel")
    def restore_cancel():
        return app.state.restore.cancel()

    @app.post("/api/transfer/pack")
    def transfer_pack(body: TransferPackIn):
        ids = [str(item_id).strip() for item_id in body.item_ids or [] if str(item_id).strip()] or None
        try:
            return app.state.transfer.start_pack(base_dir(), body.out_dir, body.chunk_gb, ids)
        except JobBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        except TransferError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/transfer")
    def transfer_status():
        return app.state.transfer.status()

    @app.post("/api/transfer/cancel")
    def transfer_cancel():
        return app.state.transfer.cancel()

    @app.post("/api/transfer/verify")
    def transfer_verify(body: TransferVerifyIn):
        try:
            return app.state.transfer.start_verify(body.in_dir)
        except JobBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        except TransferError as exc:
            raise HTTPException(400, str(exc)) from exc
