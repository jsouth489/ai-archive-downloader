"""Runtime configuration. Secrets such as HF_TOKEN are never stored here."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from app.util import read_json

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_DIR = Path(__file__).resolve().parent
APP_NAME = "Offline AI Archive"
APP_SLUG = "offline-ai-archive"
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
    "schedule_days": [0, 1, 2, 3, 4, 5, 6],  # weekday numbers, Monday is 0; empty means every day
    "max_retries": 5,
    "retry_base_seconds": 5.0,
    "retry_cap_seconds": 300.0,
    "http_engine": "auto",
    "aria2_connections": 4,
    "updates_enabled": False,
    "updates_interval_hours": 24,
    "auto_refresh_enabled": False,
    "auto_refresh_time": "03:00",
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
    "scan_pickles": True,
    "lmstudio_models_dir": "",
    "catalog_feed_url": "",
    "license_policy_enforced": False,
    "team_session_hours": 12,
    "scrub_interval_hours": 168,
    "app_update_repo": "",  # owner/name of this app's GitHub repo, for the app update check
    "parity_percent": 0,  # PAR2 repair data as a percent of each folder; 0 is off
    "auto_export_manifest": False,
    "mirror_interval_hours": 0,
    "mirror_target": "",
    "wheel_python": "3.12",
    "wheel_platform": "win_amd64",
    "auto_resolve_hf": True,
    "policy": {
        "block_license_kinds": [],
        "block_pickle": False,
        # New archives stop a download whose pickle scan finds code that runs on load.
        # An archive saved before v9 has no such rule stored, and keeps working as it did.
        "block_unsafe_pickle": True,
        "block_gated": False,
        "max_item_gb": None,
        "allow_ids": [],
        "note": "",
    },
}


def is_source_checkout(root: Path = ROOT) -> bool:
    """True when running from a git checkout or source folder, not an installed package."""
    return (root / "pyproject.toml").is_file() and (root / "static" / "index.html").is_file()


def static_dir(root: Path = ROOT, package_dir: Path = PACKAGE_DIR) -> Path:
    """The web UI folder: static/ in a source folder, app/webui in an installed package."""
    source = root / "static"
    if (source / "index.html").is_file():
        return source
    return package_dir / "webui"


def shipped_catalog(root: Path = ROOT, package_dir: Path = PACKAGE_DIR) -> Path:
    """The catalog that ships with this version of the app."""
    source = root / "data" / "catalog.json"
    if source.is_file():
        return source
    return package_dir / "shipped" / "catalog.json"


def user_data_dir(platform: str | None = None, env: dict | None = None, home: Path | None = None) -> Path:
    """Per-user folder for settings and keys when the app is installed (never site-packages)."""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    home = home or Path.home()
    if platform == "win32":
        base = env.get("APPDATA") or str(home / "AppData" / "Roaming")
        return Path(base) / APP_NAME
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP_NAME
    base = env.get("XDG_DATA_HOME") or str(home / ".local" / "share")
    return Path(base) / APP_SLUG


def default_data_dir(env: dict | None = None, root: Path = ROOT) -> Path:
    env = os.environ if env is None else env
    if env.get("AI_ARCHIVE_DATA_DIR"):
        return Path(env["AI_ARCHIVE_DATA_DIR"])
    if is_source_checkout(root):
        return root / "data"
    return user_data_dir(env=env)


def _catalog_version(path: Path) -> str:
    try:
        return str(json.loads(path.read_text(encoding="utf-8")).get("version") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def resolve_catalog(data_dir: Path, env: dict | None = None, shipped: Path | None = None) -> Path:
    """AI_ARCHIVE_CATALOG wins. Otherwise a catalog in the data folder is used only when it is
    at least as new as the shipped one, so an old copy left in a volume never hides an upgrade."""
    env = os.environ if env is None else env
    if env.get("AI_ARCHIVE_CATALOG"):
        return Path(env["AI_ARCHIVE_CATALOG"])
    shipped = shipped or shipped_catalog()
    local = Path(data_dir) / "catalog.json"
    if local.is_file() and (not shipped.is_file() or local.resolve() == shipped.resolve()):
        return local
    if local.is_file() and _catalog_version(local) >= _catalog_version(shipped):
        return local
    return shipped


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
    lock_kind: str = "app"  # "sync" for offline-ai-archive sync, shown to another copy that finds the lock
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
    allow_network: bool = False
    trusted_clients: tuple[str, ...] = ()
    api_token: str | None = None
    base_dir_chosen: bool = True
    second_opinion: object | None = None

    @classmethod
    def from_env(cls) -> AppConfig:
        data_dir = default_data_dir()
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass  # the folder is reported when the app first writes to it
        user_config_path = data_dir / "user_config.json"
        stored = read_json(user_config_path) or {}
        chosen = os.environ.get("AI_ARCHIVE_BASE") or stored.get("base_dir")
        base = chosen or DEFAULT_BASE_DIR
        fake_polls = int(os.environ.get("AI_ARCHIVE_FAKE_POLLS", "8"))
        return cls(
            base_dir=base,
            catalog_path=resolve_catalog(data_dir),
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
            allow_network=os.environ.get("AI_ARCHIVE_ALLOW_NETWORK") == "1",
            base_dir_chosen=bool(chosen),
        )
