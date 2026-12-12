"""Application factory and the uvicorn entrypoint."""

from __future__ import annotations

import os
import threading
import webbrowser
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import register_routes
from app.catalog import Catalog
from app.config import ROOT, AppConfig
from app.custom_items import CustomStore
from app.disk import SystemDisk
from app.downloaders import FakeDownloader, RealDownloader
from app.metadata import MetadataService
from app.prereqs import PrereqChecker, TokenStore
from app.queue_manager import QueueManager, SystemClock
from app.state import StateStore


def create_app(config: AppConfig | None = None) -> FastAPI:
    config = config or AppConfig.from_env()
    catalog = Catalog.load(config.catalog_path)
    tokens = TokenStore()
    started = [item["id"] for item in catalog.items.values() if item.get("started")]
    state = StateStore(config.base_dir, started)
    if config.settings:
        state.update_settings(config.settings)
    custom = CustomStore(config.custom_path, config.base_dir)
    clock = config.clock or SystemClock()
    disk = config.disk or SystemDisk()
    if config.downloader is not None:
        downloader = config.downloader
    elif config.fake_downloads:
        downloader = FakeDownloader(polls=config.fake_polls)
    else:
        downloader = RealDownloader()
    prereqs = PrereqChecker(tokens, config.prereq_runner)
    queue = QueueManager(catalog, state, custom, downloader, clock, disk, tokens.get)
    meta = MetadataService(config.hf_api_base, config.github_api_base, tokens.get, config.metadata_client)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if config.autostart:
            queue.start_background()
        if config.open_browser:
            url = f"http://{config.host}:{config.port}"
            threading.Timer(0.8, lambda: webbrowser.open(url)).start()
        yield
        queue.shutdown()

    app = FastAPI(title="Offline AI Archive", lifespan=lifespan)
    app.state.config = config
    app.state.catalog = catalog
    app.state.tokens = tokens
    app.state.state = state
    app.state.custom = custom
    app.state.queue = queue
    app.state.prereqs = prereqs
    app.state.meta = meta
    register_routes(app)
    return app


app = None
if os.environ.get("AI_ARCHIVE_NO_DEFAULT_APP") != "1":
    app = create_app()
