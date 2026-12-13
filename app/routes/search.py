"""Offline search over the catalog and archived model cards."""

from __future__ import annotations

from fastapi import FastAPI


def register(app: FastAPI) -> None:
    @app.post("/api/search/rebuild")
    def search_rebuild():
        items = app.state.catalog.all_items(app.state.custom.items())
        records = app.state.state.snapshot()["items"]
        base = app.state.state.base_dir if app.state.state.chosen else None
        return app.state.search.build(items, records, base)

    @app.get("/api/search")
    def search(q: str = "", limit: int = 20):
        return app.state.search.search(q, limit)

    @app.get("/api/search/status")
    def search_status():
        return app.state.search.status()
