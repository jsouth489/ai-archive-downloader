"""Edition and license file, and the signed catalog feed."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.catalog_feed import CatalogFeed, FeedError
from app.editions import Edition, LicenseError, require_feature


class LicenseIn(BaseModel):
    text: str = Field(max_length=65536)


class FeedTokenIn(BaseModel):
    token: str = Field(default="", max_length=4096)


def register(app: FastAPI) -> None:
    if getattr(app.state, "edition", None) is None:
        app.state.edition = Edition.load(app.state.config.data_dir)
    if getattr(app.state, "catalog_feed", None) is None:
        app.state.catalog_feed = CatalogFeed(
            app.state.config.data_dir,
            lambda: app.state.catalog.data,
            app.state.state.settings,
            fetch=getattr(app.state.config, "feed_fetch", None),
        )

    @app.get("/api/edition")
    def edition_status():
        return app.state.edition.status(app.state.state.settings())

    @app.post("/api/edition/license")
    def install_license(body: LicenseIn):
        try:
            return app.state.edition.install(body.text)
        except LicenseError as exc:
            raise HTTPException(400, f"The license was not installed: {exc}") from exc

    @app.delete("/api/edition/license")
    def remove_license():
        return app.state.edition.remove()

    @app.get("/api/catalog-feed")
    def feed_status():
        return app.state.catalog_feed.status()

    @app.post("/api/catalog-feed/check")
    def feed_check():
        try:
            require_feature(app.state.edition, "team_catalog_feeds", app.state.state.settings())
        except LicenseError as exc:
            raise HTTPException(403, str(exc)) from exc
        return app.state.catalog_feed.check()

    @app.post("/api/catalog-feed/apply")
    def feed_apply():
        try:
            return app.state.catalog_feed.apply()
        except FeedError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/catalog-feed/revert")
    def feed_revert():
        return app.state.catalog_feed.revert()

    @app.post("/api/catalog-feed/token")
    def feed_token(body: FeedTokenIn):
        try:
            return app.state.catalog_feed.set_token(body.token)
        except FeedError as exc:
            raise HTTPException(400, str(exc)) from exc
