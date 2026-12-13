"""Application factory and the uvicorn entrypoint."""

from __future__ import annotations

import os
import threading
import webbrowser
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.agent_access import AgentAccess, local_url
from app.api import register_routes
from app.catalog import Catalog
from app.catalog_updater import CatalogUpdater
from app.checksums import ChecksumCache
from app.checksums import default_fetch as checksum_fetch
from app.config import ROOT, AppConfig  # noqa: F401 - ROOT is re-exported for tests and tools
from app.custom_items import CustomStore
from app.disk import SystemDisk
from app.downloaders import FakeDownloader, RealDownloader
from app.drift_watch import DriftWatch
from app.installers import InstallerJobs
from app.metadata import MetadataService
from app.notifications import NotificationCenter
from app.prereqs import PrereqChecker, TokenStore
from app.queue_manager import QueueManager, SystemClock
from app.second_opinion import run_second_opinion
from app.security import LocalGuard, build_allowed_hosts, new_api_token
from app.state import StateStore
from app.util import read_json


def create_app(config: AppConfig | None = None) -> FastAPI:
    config = config or AppConfig.from_env()
    catalog = Catalog.load(config.catalog_path)
    tokens = TokenStore()
    started = [item["id"] for item in catalog.items.values() if item.get("started")]
    state = StateStore(config.base_dir, started, chosen=config.base_dir_chosen)
    if config.settings:
        state.update_settings(config.settings)
    stored = read_json(config.user_config_path) or {}
    if state.settings().get("post_queue_command_enabled") and stored.get("allow_post_queue_command") is not True:
        # The custom command only runs when this computer's own config allows it.
        state.update_settings({"post_queue_command_enabled": False})
    custom = CustomStore(config.custom_path, config.base_dir, mirror=config.base_dir_chosen)
    clock = config.clock or SystemClock()
    disk = config.disk or SystemDisk()
    if config.downloader is not None:
        downloader = config.downloader
    elif config.fake_downloads:
        downloader = FakeDownloader(polls=config.fake_polls)
    else:
        downloader = RealDownloader()
    prereqs = PrereqChecker(tokens, config.prereq_runner)
    second_opinion = config.second_opinion
    if second_opinion is None and not config.fake_downloads and config.downloader is None:
        second_opinion = run_second_opinion
    queue = QueueManager(
        catalog,
        state,
        custom,
        downloader,
        clock,
        disk,
        tokens.get,
        checksum_fetch=config.checksum_fetch or checksum_fetch,
        notifications=NotificationCenter(),
        second_opinion=second_opinion,
    )
    drift = DriftWatch(
        catalog,
        state,
        custom,
        config.checksum_fetch or checksum_fetch,
        tokens.get,
        queue.notifications,
        config.data_dir,
    )
    agent = AgentAccess(config.data_dir, local_url(config.host, config.port), state.settings)
    meta = MetadataService(config.hf_api_base, config.github_api_base, tokens.get, config.metadata_client)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        agent.sync()
        if config.autostart:
            queue.start_background()
            drift.start_background()
        if config.open_browser:
            url = f"http://{config.host}:{config.port}"
            threading.Timer(0.8, lambda: webbrowser.open(url)).start()
        yield
        drift.shutdown()
        agent.close()
        queue.shutdown()

    app = FastAPI(title="Offline AI Archive", lifespan=lifespan)
    api_token = config.api_token or new_api_token()
    app.add_middleware(
        LocalGuard,
        allowed_hosts=build_allowed_hosts(config.host, config.allowed_hosts),
        token=api_token,
        agent_token=lambda: agent.token,
    )
    app.state.config = config
    app.state.api_token = api_token
    app.state.catalog = catalog
    app.state.tokens = tokens
    app.state.state = state
    app.state.custom = custom
    app.state.queue = queue
    app.state.prereqs = prereqs
    app.state.installer = InstallerJobs(config.prereq_runner)
    app.state.latest_fetch = config.latest_fetch
    app.state.checksums = ChecksumCache(config.data_dir / "checksum_cache.json")
    app.state.checksum_fetch = config.checksum_fetch or checksum_fetch
    app.state.notifications = queue.notifications
    app.state.updater = config.updater or CatalogUpdater(fetch=config.update_fetch)
    app.state.hf_whoami = config.hf_whoami
    app.state.meta = meta
    app.state.drift = drift
    app.state.agent = agent
    register_routes(app)
    return app


app = None
if os.environ.get("AI_ARCHIVE_NO_DEFAULT_APP") != "1":
    app = create_app()
