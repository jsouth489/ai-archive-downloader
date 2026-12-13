"""Runtime configuration. Secrets such as HF_TOKEN are never stored here."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from app.util import read_json

ROOT = Path(__file__).resolve().parents[1]
# Suggested folder until the user picks one. Nothing is written there, and nothing
# downloads, until a folder is chosen in the app or set with AI_ARCHIVE_BASE.
DEFAULT_BASE_DIR = str(Path.home() / "AI Archive")

DEFAULT_SETTINGS = {
    "max_concurrent": 2,
    "throttle_enabled": False,
    "throttle_mbps": 10.0,
    "min_free_gb": 20.0,
    "schedule_enabled": False,
    "schedule_start_hour": 22,
    "schedule_end_hour": 7,
    "schedule_override": False,
    "max_retries": 5,
    "retry_base_seconds": 5.0,
    "retry_cap_seconds": 300.0,
    "http_engine": "auto",
    "aria2_connections": 4,
    "updates_enabled": False,
    "updates_interval_hours": 24,
    "drift_check_hours": 24,
    "agent_queue_enabled": False,
    "auto_verify_checksums": True,
    "checksum_max_retries": 2,
    "second_opinion_verify": True,
    "desktop_notifications": True,
    "webhook_url": "",
    "post_queue_hook": "none",
    "post_queue_command": "",
    "post_queue_command_enabled": False,
    "shutdown_armed": False,
}


@dataclass
class AppConfig:
    base_dir: str
    catalog_path: Path
    data_dir: Path
    custom_path: Path
    user_config_path: Path
    fake_downloads: bool = False
    fake_polls: int = 8
    autostart: bool = True
    hf_api_base: str = "https://huggingface.co"
    github_api_base: str = "https://api.github.com"
    host: str = "127.0.0.1"
    port: int = 8765
    open_browser: bool = False
    clock: object | None = None
    disk: object | None = None
    downloader: object | None = None
    prereq_runner: object | None = None
    metadata_client: object | None = None
    latest_fetch: object | None = None
    checksum_fetch: object | None = None
    update_fetch: object | None = None
    updater: object | None = None
    hf_whoami: object | None = None
    settings: dict = field(default_factory=lambda: dict(DEFAULT_SETTINGS))
    allowed_hosts: tuple[str, ...] = ()
    api_token: str | None = None
    base_dir_chosen: bool = True
    second_opinion: object | None = None

    @classmethod
    def from_env(cls) -> AppConfig:
        data_dir = Path(os.environ.get("AI_ARCHIVE_DATA_DIR", ROOT / "data"))
        user_config_path = data_dir / "user_config.json"
        stored = read_json(user_config_path) or {}
        chosen = os.environ.get("AI_ARCHIVE_BASE") or stored.get("base_dir")
        base = chosen or DEFAULT_BASE_DIR
        fake_polls = int(os.environ.get("AI_ARCHIVE_FAKE_POLLS", "8"))
        return cls(
            base_dir=base,
            catalog_path=Path(os.environ.get("AI_ARCHIVE_CATALOG", data_dir / "catalog.json")),
            data_dir=data_dir,
            custom_path=data_dir / "custom_items.json",
            user_config_path=user_config_path,
            fake_downloads=os.environ.get("AI_ARCHIVE_FAKE_DOWNLOADS") == "1",
            fake_polls=fake_polls,
            autostart=os.environ.get("AI_ARCHIVE_AUTOSTART", "1") != "0",
            hf_api_base=os.environ.get("HF_API_BASE", "https://huggingface.co").rstrip("/"),
            github_api_base=os.environ.get("GITHUB_API_BASE", "https://api.github.com").rstrip("/"),
            host=os.environ.get("AI_ARCHIVE_HOST", "127.0.0.1"),
            port=int(os.environ.get("AI_ARCHIVE_PORT", "8765")),
            open_browser=os.environ.get("AI_ARCHIVE_OPEN_BROWSER") == "1",
            base_dir_chosen=bool(chosen),
        )
