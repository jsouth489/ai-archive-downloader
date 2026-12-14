"""Favorites and named lists: star rows, group them, queue, export, import and plan from a list."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.model_lists import CollectionError, export_list, match_import
from app.queue_manager import QueueError, SpaceRequired


class ListIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    item_ids: list[str] = Field(default_factory=list, max_length=2000)


class RenameIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class ListItemsIn(BaseModel):
    add: list[str] = Field(default_factory=list, max_length=2000)
    remove: list[str] = Field(default_factory=list, max_length=2000)


class ListQueueIn(BaseModel):
    confirm_space: bool = False
    force: bool = False


class ListPlanIn(BaseModel):
    drive_gb: float = Field(gt=0, le=1_000_000)
    vram_gb: float | None = Field(default=None, ge=0, le=100_000)
    ram_gb: float | None = Field(default=None, ge=0, le=100_000)
    reserve_pct: float = Field(default=5, ge=0, le=50)
    one_variant: bool = True


class ImportIn(BaseModel):
    payload: dict


def _fail(exc: CollectionError):
    raise HTTPException(exc.status, exc.message) from exc


def register(app: FastAPI) -> None:
    def merged() -> list[dict]:
        return app.state.catalog.all_items(app.state.custom.items())

    def known_ids() -> set[str]:
        return {item["id"] for item in merged()}

    def check_known(ids: list[str]) -> None:
        known = known_ids()
        unknown = [item_id for item_id in ids if item_id not in known]
        if unknown:
            raise HTTPException(404, f"{len(unknown)} of those rows are not in the catalog.")

    def summary(entry: dict) -> dict:
        by_id = {item["id"]: item for item in merged()}
        records = app.state.state.snapshot()["items"]
        present = [by_id[i] for i in entry["items"] if i in by_id]
        done = sum(1 for item in present if (records.get(item["id"]) or {}).get("status") == "completed")
        gb = round(sum(float(item.get("gb") or 0) for item in present), 2)
        return {**entry, "count": len(entry["items"]), "missing": len(entry["items"]) - len(present), "done": done, "gb": gb}

    @app.get("/api/favorites")
    def favorites():
        return {"items": app.state.lists.favorites()}

    @app.put("/api/favorites/{item_id}")
    def star(item_id: str):
        check_known([item_id])
        try:
            return {"items": app.state.lists.set_favorite(item_id, True)}
        except CollectionError as exc:
            _fail(exc)

    @app.delete("/api/favorites/{item_id}")
    def unstar(item_id: str):
        try:
            return {"items": app.state.lists.set_favorite(item_id, False)}
        except CollectionError as exc:
            _fail(exc)

    @app.get("/api/lists")
    def lists():
        return {"lists": [summary(entry) for entry in app.state.lists.lists()], "warning": app.state.lists.warning}

    @app.post("/api/lists")
    def create(body: ListIn):
        check_known(body.item_ids)
        try:
            return summary(app.state.lists.create(body.name, body.item_ids))
        except CollectionError as exc:
            _fail(exc)

    @app.post("/api/lists/import")
    def import_list(body: ImportIn):
        try:
            name, found, missing = match_import(body.payload, merged())
            entry = app.state.lists.create(name, found)
        except CollectionError as exc:
            _fail(exc)
        return {**summary(entry), "not_found": missing}

    @app.get("/api/lists/{list_id}")
    def get_list(list_id: str):
        try:
            entry = app.state.lists.get(list_id)
        except CollectionError as exc:
            _fail(exc)
        return summary(entry)

    @app.patch("/api/lists/{list_id}")
    def rename(list_id: str, body: RenameIn):
        try:
            return summary(app.state.lists.rename(list_id, body.name))
        except CollectionError as exc:
            _fail(exc)

    @app.delete("/api/lists/{list_id}")
    def delete(list_id: str):
        try:
            app.state.lists.delete(list_id)
        except CollectionError as exc:
            _fail(exc)
        return {"ok": True}

    @app.post("/api/lists/{list_id}/items")
    def change(list_id: str, body: ListItemsIn):
        check_known(body.add)
        try:
            return summary(app.state.lists.change_items(list_id, add=body.add, remove=body.remove))
        except CollectionError as exc:
            _fail(exc)

    @app.post("/api/lists/{list_id}/queue")
    def queue_list(list_id: str, body: ListQueueIn):
        try:
            entry = app.state.lists.get(list_id)
        except CollectionError as exc:
            _fail(exc)
        known = known_ids()
        ids = [item_id for item_id in entry["items"] if item_id in known]
        if not ids:
            raise HTTPException(400, "That list has no catalog rows to queue.")
        try:
            return app.state.queue.enqueue(ids, confirm_space=body.confirm_space, force=body.force)
        except SpaceRequired as exc:
            raise HTTPException(409, {"message": exc.preflight["message"], "preflight": exc.preflight}) from exc
        except QueueError as exc:
            raise HTTPException(400, exc.message) from exc

    @app.get("/api/lists/{list_id}/export")
    def export(list_id: str):
        try:
            entry = app.state.lists.get(list_id)
        except CollectionError as exc:
            _fail(exc)
        return export_list(entry, {item["id"]: item for item in merged()})

    @app.post("/api/lists/{list_id}/plan")
    def plan_list(list_id: str, body: ListPlanIn):
        from app.planner import plan

        try:
            entry = app.state.lists.get(list_id)
        except CollectionError as exc:
            _fail(exc)
        wanted = set(entry["items"])
        subset = [item for item in merged() if item["id"] in wanted]
        if not subset:
            raise HTTPException(400, "That list has no catalog rows to plan.")
        records = app.state.state.snapshot()["items"]
        result = plan(
            subset,
            records,
            body.drive_gb,
            vram_gb=body.vram_gb,
            ram_gb=body.ram_gb,
            reserve_pct=body.reserve_pct,
            one_variant=body.one_variant,
            suites=app.state.catalog.data.get("suites") or [],
        )
        return {**result, "list": {"id": entry["id"], "name": entry["name"]}}
