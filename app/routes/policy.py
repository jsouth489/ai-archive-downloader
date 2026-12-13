"""Policy rules for what may be queued."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.policy import check_queue, describe, get_policy, is_active, validate_policy


class PolicyCheckIn(BaseModel):
    item_ids: list[str] = Field(default_factory=list, max_length=5000)


def register(app: FastAPI) -> None:
    def current() -> dict:
        return get_policy(app.state.state.settings())

    @app.get("/api/policy")
    def read_policy():
        policy = current()
        return {"policy": policy, "active": is_active(policy), "summary": describe(policy)}

    @app.put("/api/policy")
    def write_policy(body: dict):
        raw = body.get("policy", body) if isinstance(body, dict) else body
        if isinstance(raw, dict) and "block_unsafe_pickle" not in raw:
            # A client from before v9 does not know this rule, so leave it as it is.
            raw = {**raw, "block_unsafe_pickle": current().get("block_unsafe_pickle", False)}
        try:
            policy = validate_policy(raw)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        app.state.state.update_settings({"policy": policy})
        saved = current()
        return {"policy": saved, "active": is_active(saved), "summary": describe(saved)}

    @app.post("/api/policy/check")
    def check_policy(body: PolicyCheckIn):
        catalog = app.state.catalog
        custom_items = app.state.custom.items()
        items = []
        unknown = []
        for item_id in body.item_ids:
            item = catalog.get(item_id, custom_items)
            if item is None:
                unknown.append(item_id)
            else:
                items.append(item)
        if unknown:
            raise HTTPException(404, "Unknown item: " + ", ".join(unknown[:10]))
        records = app.state.state.snapshot()["items"]
        return check_queue(items, records, current())
