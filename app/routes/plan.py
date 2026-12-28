"""Fit-to-drive planner and first-launch starter packs."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.drive_recipes import get_recipe, list_recipes, plan_recipe
from app.fit_advisor import advise_item
from app.planner import plan
from app.queue_manager import QueueError, SpaceRequired
from app.starter_packs import get_starter_pack, list_starter_packs, plan_starter_pack


class PlannerIn(BaseModel):
    drive_gb: float = Field(gt=0, le=1_000_000)
    vram_gb: float | None = Field(default=None, ge=0, le=100_000)
    ram_gb: float | None = Field(default=None, ge=0, le=100_000)
    goals: list[str] = Field(default_factory=list, max_length=50)
    tiers: list[str] = Field(default_factory=list, max_length=3)
    include_ids: list[str] = Field(default_factory=list, max_length=500)
    exclude_ids: list[str] = Field(default_factory=list, max_length=500)
    exclude_tags: list[str] = Field(default_factory=list, max_length=20)
    free_gb: float | None = Field(default=None, ge=0, le=1_000_000)
    use_free_space: bool = False
    reserve_pct: float = Field(default=5, ge=0, le=50)
    one_variant: bool = True


class PlannerQueueIn(PlannerIn):
    confirm_space: bool = False


class StarterQueueIn(BaseModel):
    confirm_space: bool = False


def _context(app: FastAPI) -> tuple[list[dict], dict, list[dict]]:
    items = app.state.catalog.all_items(app.state.custom.items())
    records = app.state.state.snapshot()["items"]
    return items, records, app.state.catalog.data.get("suites") or []


def _plan(app: FastAPI, body: PlannerIn) -> dict:
    items, records, suites = _context(app)
    free_gb = body.free_gb
    if body.use_free_space and free_gb is None:
        free = app.state.queue.disk.free_bytes(app.state.state.base_dir)
        if free is not None:
            free_gb = free / 1e9
    result = plan(
        items,
        records,
        body.drive_gb,
        vram_gb=body.vram_gb,
        ram_gb=body.ram_gb,
        goals=body.goals,
        include_ids=body.include_ids,
        exclude_ids=body.exclude_ids,
        exclude_tags=body.exclude_tags,
        free_gb=free_gb,
        reserve_pct=body.reserve_pct,
        one_variant=body.one_variant,
        suites=suites,
        tiers=body.tiers,
    )
    by_id = {item["id"]: item for item in items}
    fit_free = result.get("free_gb")
    for row in result.get("items") or []:
        item = by_id.get(row.get("id"))
        if item:
            fit = advise_item(item, records.get(item["id"]), body.ram_gb, body.vram_gb, fit_free)
            row["fit"] = fit["fit"]
            row["fit_reason"] = fit["reason"]
            row["gpu_fit"] = fit.get("gpu_fit")
            row["gpu_ram_fit"] = fit.get("gpu_ram_fit")
    return result


def _enqueue(app: FastAPI, result: dict, confirm_space: bool) -> dict:
    ids = result["download_ids"]
    if not ids:
        raise HTTPException(400, "Everything in this plan is already archived, so there is nothing to queue.")
    try:
        queued = app.state.queue.enqueue(ids, confirm_space=confirm_space)
    except SpaceRequired as exc:
        raise HTTPException(409, {"message": exc.preflight["message"], "preflight": exc.preflight}) from exc
    except QueueError as exc:
        raise HTTPException(400, exc.message) from exc
    return {"plan": result, "result": queued}


def register(app: FastAPI) -> None:
    @app.post("/api/planner")
    def planner(body: PlannerIn):
        return _plan(app, body)

    @app.post("/api/planner/queue")
    def planner_queue(body: PlannerQueueIn):
        return _enqueue(app, _plan(app, body), body.confirm_space)

    @app.get("/api/starter-packs")
    def starter_packs():
        items, records, suites = _context(app)
        return {"packs": list_starter_packs(items, records, suites)}

    @app.post("/api/starter-packs/{pack_id}/queue")
    def starter_pack_queue(pack_id: str, body: StarterQueueIn):
        pack = get_starter_pack(pack_id)
        if pack is None:
            raise HTTPException(404, "Unknown starter pack.")
        items, records, suites = _context(app)
        return _enqueue(app, plan_starter_pack(pack, items, records, suites), body.confirm_space)

    @app.get("/api/drive-recipes")
    def drive_recipes():
        items, records, suites = _context(app)
        return {"recipes": list_recipes(items, records, suites)}

    @app.post("/api/drive-recipes/{recipe_id}/plan")
    def drive_recipe_plan(recipe_id: str):
        recipe = get_recipe(recipe_id)
        if recipe is None:
            raise HTTPException(404, "Unknown drive recipe.")
        items, records, suites = _context(app)
        return plan_recipe(recipe, items, records, suites)
