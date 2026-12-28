"""Application factory and the uvicorn entrypoint."""

from __future__ import annotations

import os
import threading
import webbrowser
from contextlib import asynccontextmanager
from urllib.request import urlopen

from fastapi import FastAPI

from app.agent_access import AgentAccess, local_url
from app.api import register_routes
from app.archive_space import ArchiveSpaceMeter
from app.audit import AuditLog
from app.auto_refresh import AutoRefresh
from app.catalog import Catalog
from app.catalog_feed import effective_catalog_path
from app.catalog_updater import CatalogUpdater
from app.checksums import ChecksumCache
from app.checksums import default_fetch as checksum_fetch
from app.config import ROOT, AppConfig  # noqa: F401 - ROOT is re-exported for tests and tools
from app.custom_items import CustomStore
from app.disk import SystemDisk
from app.downloaders import FakeDownloader, RealDownloader
from app.drift_watch import DriftWatch
from app.editions import load_plugins
from app.installer_fetch import InstallerFetchJob
from app.installers import InstallerJobs
from app.llama_serve import LlamaServe
from app.metadata import MetadataService
from app.model_lists import Collections
from app.notifications import NotificationCenter
from app.parity import Parity
from app.prereqs import PrereqChecker, TokenStore
from app.queue_manager import QueueManager, SystemClock
from app.repo_refresh import RepoRefresh
from app.runtimes import Runtimes
from app.scrub import Scrubber
from app.search_index import SearchIndex
from app.second_opinion import run_second_opinion
from app.secretbox import CIVITAI_TOKEN_FILE, TokenVault
from app.security import LocalGuard, build_allowed_hosts, new_api_token, parse_networks, trusted_client_networks
from app.self_update import SelfUpdate
from app.state import StateStore
from app.team import TeamService
from app.update_watch import UpdateWatch
from app.util import read_json


def create_app(config: AppConfig | None = None) -> FastAPI:
    config = config or AppConfig.from_env()
    catalog = Catalog.load(effective_catalog_path(config.catalog_path, config.data_dir))
    tokens = TokenStore(TokenVault(config.data_dir))
    civitai_tokens = TokenStore(TokenVault(config.data_dir, filename=CIVITAI_TOKEN_FILE))
    started = [item["id"] for item in catalog.items.values() if item.get("started")]
    state = StateStore(config.base_dir, started, chosen=config.base_dir_chosen, lock_kind=config.lock_kind)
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
    scrubber = Scrubber(state, lambda: catalog.all_items(custom.items()), queue.notifications, config.data_dir)
    agent = AgentAccess(config.data_dir, local_url(config.host, config.port), state.settings)
    updater = config.updater or CatalogUpdater(fetch=config.update_fetch)
    update_watch = UpdateWatch(
        updater,
        lambda: catalog.all_items(custom.items()),
        state,
        queue.notifications,
        config.data_dir,
    )
    queue.civitai_token_getter = civitai_tokens.get
    meta = MetadataService(config.hf_api_base, config.github_api_base, tokens.get, config.metadata_client, civitai_token_getter=civitai_tokens.get)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        agent.sync()
        if config.autostart:
            queue.start_background()
            drift.start_background()
            scrubber.start_background()
            update_watch.start_background()
            app.state.autosync.start_background()
            app.state.auto_refresh.start_background()
        if config.open_browser:
            url = f"http://{config.host}:{config.port}"
            threading.Timer(0.8, lambda: webbrowser.open(url)).start()
        yield
        drift.shutdown()
        scrubber.shutdown()
        update_watch.shutdown()
        app.state.autosync.shutdown()
        app.state.auto_refresh.shutdown()
        app.state.llama_serve.shutdown()
        app.state.archive_space.shutdown()
        agent.close()
        queue.shutdown()

    app = FastAPI(title="Offline AI Archive", lifespan=lifespan)
    api_token = config.api_token or new_api_token()
    app.add_middleware(
        LocalGuard,
        allowed_hosts=build_allowed_hosts(config.host, config.allowed_hosts),
        token=api_token,
        agent_token=lambda: agent.token,
        allow_network=config.allow_network,
        trusted_clients=parse_networks(config.trusted_clients) + trusted_client_networks(),
    )
    app.state.config = config
    app.state.api_token = api_token
    app.state.catalog = catalog
    app.state.tokens = tokens
    app.state.civitai_tokens = civitai_tokens
    app.state.state = state
    app.state.custom = custom
    app.state.queue = queue
    app.state.prereqs = prereqs
    app.state.installer = InstallerJobs(config.prereq_runner)
    app.state.latest_fetch = config.latest_fetch
    app.state.checksums = ChecksumCache(config.data_dir / "checksum_cache.json")
    app.state.checksum_fetch = config.checksum_fetch or checksum_fetch
    app.state.notifications = queue.notifications
    app.state.updater = updater
    app.state.update_watch = update_watch
    app.state.hf_whoami = config.hf_whoami
    app.state.meta = meta
    app.state.drift = drift
    app.state.scrub = scrubber
    app.state.app_update = SelfUpdate(config.data_dir, lambda: state.settings().get("app_update_repo", ""), fetch=config.latest_fetch)
    app.state.parity = Parity(lambda: state.base_dir, lambda: state.settings().get("parity_percent", 0), queue._has_active_work)
    app.state.agent = agent
    app.state.runtimes = Runtimes(config.data_dir, lambda: state.base_dir, state.settings)
    app.state.llama_serve = LlamaServe(app.state.runtimes)
    app.state.repo_refresh = RepoRefresh(
        catalog,
        state,
        custom,
        queue,
        config.checksum_fetch or checksum_fetch,
        tokens.get,
        config.data_dir,
    )
    app.state.auto_refresh = AutoRefresh(
        app.state.repo_refresh,
        state,
        config.data_dir,
        catalog_check=lambda: updater.check(catalog.all_items(custom.items())),
        catalog_status=updater.status,
    )
    app.state.team = TeamService(config.data_dir, settings=state.settings)
    app.state.audit = AuditLog(config.data_dir)
    app.state.search = SearchIndex(config.data_dir)
    app.state.lists = Collections(config.data_dir, base_dir=config.base_dir, mirror=config.base_dir_chosen)
    app.state.installer_fetch = InstallerFetchJob(config.data_dir)
    app.state.installer_opener = urlopen
    app.state.archive_space = ArchiveSpaceMeter()
    register_routes(app)
    app.state.plugins = load_plugins(app, app.state.edition)
    return app


app = None
if os.environ.get("AI_ARCHIVE_NO_DEFAULT_APP") != "1":
    app = create_app()
