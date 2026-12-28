"""HTTP API for the local archive manager."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictInt

from app.config import static_dir
from app.custom_items import build_custom_item, find_duplicate
from app.paths import resolve_under
from app.util import REPO_TYPES, read_json


class NoStoreStatic(StaticFiles):
    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-store"
        return response


ROOT = Path(__file__).resolve().parents[1]
STATIC = static_dir()

ALLOWED_METHODS = {"hf_snapshot", "hf_files", "git", "http", "modelscope", "ollama"}
METHOD_HELP = "Method must be a Hugging Face snapshot, Hugging Face files, git, http, ModelScope, or Ollama."
ALLOWED_TIERS = {"core", "crown", "opt"}


class QueueIn(BaseModel):
    item_ids: list[str] = Field(default_factory=list)
    pack_id: str | None = None
    confirm_space: bool = False
    force: bool = False


class ReorderIn(BaseModel):
    id: str
    direction: str


class OnNasIn(BaseModel):
    enabled: bool


class SettingsIn(BaseModel):
    max_concurrent: int | None = None
    throttle_enabled: bool | None = None
    throttle_mbps: float | None = None
    min_free_gb: float | None = None
    schedule_enabled: bool | None = None
    schedule_start_hour: int | None = None
    schedule_end_hour: int | None = None
    schedule_override: bool | None = None
    schedule_days: list[StrictInt] | None = None
    max_retries: int | None = None
    retry_base_seconds: float | None = None
    retry_cap_seconds: float | None = None
    http_engine: str | None = None
    aria2_connections: int | None = None
    updates_enabled: bool | None = None
    updates_interval_hours: int | None = None
    auto_refresh_enabled: bool | None = None
    auto_refresh_time: str | None = None
    drift_check_hours: int | None = None
    agent_queue_enabled: bool | None = None
    auto_verify_checksums: bool | None = None
    checksum_max_retries: int | None = None
    second_opinion_verify: bool | None = None
    desktop_notifications: bool | None = None
    webhook_url: str | None = None
    post_queue_hook: str | None = None
    post_queue_command: str | None = None
    post_queue_command_enabled: bool | None = None
    shutdown_armed: bool | None = None
    scan_pickles: bool | None = None
    lmstudio_models_dir: str | None = None
    catalog_feed_url: str | None = None
    license_policy_enforced: bool | None = None
    team_session_hours: int | None = None
    wheel_python: str | None = None
    wheel_platform: str | None = None
    auto_resolve_hf: bool | None = None
    scrub_interval_hours: int | None = None
    parity_percent: StrictInt | None = None
    app_update_repo: str | None = None
    auto_export_manifest: bool | None = None
    mirror_interval_hours: int | None = None
    mirror_target: str | None = None


class ItemMetaIn(BaseModel):
    note: str | None = None
    tags: list[str] | None = None


class CaptureIn(BaseModel):
    path: str = Field(min_length=1, max_length=2000)


class UrlOverrideIn(BaseModel):
    url: str | None = Field(default=None, max_length=2000)


class AgentQueueIn(BaseModel):
    item_ids: list[str] = Field(min_length=1, max_length=20)
    confirm_space: bool = False


class BaseDirIn(BaseModel):
    path: str


class TokenIn(BaseModel):
    token: str = ""
    remember: bool = False
    provider: str = "hf"


class ManualIn(BaseModel):
    checked: bool


class HashIn(BaseModel):
    path: str


class BrowseQuery(BaseModel):
    path: str = ""
    name: str = ""


class NativePickerIn(BaseModel):
    path: str = ""
    title: str = ""


class InstallIn(BaseModel):
    tool: str


class PresetIn(BaseModel):
    name: str
    item_ids: list[str] = Field(default_factory=list)


class ApplyPresetIn(BaseModel):
    name: str
    confirm_space: bool = False


class InspectIn(BaseModel):
    query: str


class PinIn(BaseModel):
    revision: str = ""
    pinned: bool = True


class DriftIn(BaseModel):
    item_ids: list[str] = Field(default_factory=list)


class ApplyUpdateIn(BaseModel):
    revision: str
    confirm_space: bool = False


class BatchTextIn(BaseModel):
    text: str = ""
    suite: int = 1
    tier: str = "opt"
    category: str = "custom"
    pack_id: str | None = None
    new_pack_title: str | None = None
    queue: bool = False
    confirm_space: bool = False


PLAIN_HTTP_WARNING = "This is a plain http:// link, so the file is not protected in transit and may have no checksum to check it against."


class OverlapDismissIn(BaseModel):
    a: str
    b: str
    restore: bool = False


class CustomIn(BaseModel):
    name: str
    suite: int
    tier: str = "opt"
    method: str
    src: str = ""
    license: str = "Unknown"
    note: str = ""
    include: list[str] = Field(default_factory=list)
    download_url: str | None = None
    gated: bool = False
    estimated: bool = False
    pack_id: str | None = None
    new_pack_title: str | None = None
    files: list[dict] = Field(default_factory=list)
    snapshot_bytes: int | None = None
    page_url: str | None = None
    gb: float | None = None
    kind: str | None = None
    category: str = "custom"
    confirm_duplicate: bool = False
    confirm_plain_http: bool = False
    queue: bool = False
    confirm_space: bool = False
    repo_type: str = "model"
    hardware: dict | None = None
    source: str | None = None
    sha256: str | None = None
    file_name: str | None = None


def register_routes(app: FastAPI) -> None:
    from app.routes import (
        agent,
        catalog,
        custom,
        drives,
        editions,
        integrity,
        items,
        keys,
        lists,
        mirror,
        plan,
        policy,
        proof,
        queue,
        refresh,
        runtimes,
        search,
        settings,
        storage,
        system,
        team,
    )

    app.mount("/static", NoStoreStatic(directory=STATIC), name="static")
    modules = (catalog, queue, items, integrity, settings, system, custom, mirror, agent)
    modules += (proof, plan, refresh, runtimes, editions, drives, storage, policy, team, search, lists, keys)
    for module in modules:
        module.register(app)


def _checksum(app: FastAPI, item: dict, compute_local: bool) -> dict:
    from app.checksums import verify_item

    cached = app.state.checksums.get(item["id"]) if not compute_local else None
    if cached and not compute_local:
        return cached
    payload = verify_item(item, app.state.state.base_dir, app.state.checksum_fetch, app.state.tokens.get(), compute_local)
    app.state.checksums.put(item["id"], payload)
    return payload


def _require_item(app: FastAPI, item_id: str) -> dict:
    item = app.state.catalog.get(item_id, app.state.custom.items())
    if item is None:
        raise HTTPException(404, "Unknown item.")
    return item


def _validate_settings(values: dict) -> None:
    if "max_concurrent" in values and not 1 <= int(values["max_concurrent"]) <= 8:
        raise HTTPException(400, "Concurrency must be from 1 to 8.")
    if "throttle_mbps" in values and not 0 <= float(values["throttle_mbps"]) <= 10000:
        raise HTTPException(400, "Speed cap must be between 0 and 10000 MB/s.")
    if "min_free_gb" in values and not 0 <= float(values["min_free_gb"]) <= 100000:
        raise HTTPException(400, "Free-space threshold looks wrong.")
    for key in ("schedule_start_hour", "schedule_end_hour"):
        if key in values and not 0 <= int(values[key]) <= 23:
            raise HTTPException(400, "Schedule hours must be 0 through 23.")
    if "schedule_days" in values:
        days = values["schedule_days"]
        if not isinstance(days, list) or len(days) > 7 or any(isinstance(day, bool) or not isinstance(day, int) or not 0 <= day <= 6 for day in days):
            raise HTTPException(400, "Schedule days must be weekday numbers 0 (Monday) through 6 (Sunday).")
        values["schedule_days"] = sorted(set(days))
    if "max_retries" in values and not 0 <= int(values["max_retries"]) <= 20:
        raise HTTPException(400, "Retries must be from 0 to 20.")
    if "http_engine" in values and values["http_engine"] not in {"auto", "python", "curl", "aria2"}:
        raise HTTPException(400, "HTTP engine must be auto, python, curl, or aria2.")
    if "aria2_connections" in values and not 1 <= int(values["aria2_connections"]) <= 16:
        raise HTTPException(400, "aria2 connections must be from 1 to 16.")
    if "updates_interval_hours" in values and not 1 <= int(values["updates_interval_hours"]) <= 168:
        raise HTTPException(400, "Update check interval must be from 1 to 168 hours.")
    if "auto_refresh_time" in values:
        from app.auto_refresh import clean_time

        try:
            values["auto_refresh_time"] = clean_time(values["auto_refresh_time"])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    if "drift_check_hours" in values and not 0 <= int(values["drift_check_hours"]) <= 168:
        raise HTTPException(400, "Upstream check interval must be from 0 to 168 hours (0 turns it off).")
    from app.wheels import PLATFORMS, PYTHONS

    if "app_update_repo" in values:
        from app.self_update import REPO_PATTERN

        repo = str(values["app_update_repo"] or "").strip()
        if repo and not REPO_PATTERN.match(repo):
            raise HTTPException(400, "The app's GitHub repo must look like owner/name.")
        values["app_update_repo"] = repo
    if "parity_percent" in values and not 0 <= int(values["parity_percent"]) <= 30:
        raise HTTPException(400, "Repair file size must be from 0 to 30 percent (0 turns it off).")
    if "scrub_interval_hours" in values and not 0 <= int(values["scrub_interval_hours"]) <= 2160:
        raise HTTPException(400, "Archive check interval must be from 0 to 2160 hours (0 turns it off).")

    if "mirror_interval_hours" in values and not 0 <= int(values["mirror_interval_hours"]) <= 2160:
        raise HTTPException(400, "Mirror interval must be from 0 to 2160 hours (0 turns it off).")
    if "mirror_target" in values:
        target = str(values["mirror_target"] or "").strip()
        if len(target) > 1000 or any(ch in target for ch in "\r\n\0"):
            raise HTTPException(400, "Enter one folder path for the mirror.")
        if target and not (Path(target).is_absolute() or target.startswith("\\\\")):
            raise HTTPException(400, "Use a full folder path for the mirror.")
    if "wheel_python" in values and values["wheel_python"] not in PYTHONS:
        raise HTTPException(400, "Wheel Python version must be one of " + ", ".join(PYTHONS) + ".")
    if "wheel_platform" in values and values["wheel_platform"] not in PLATFORMS:
        raise HTTPException(400, "Wheel platform must be one of " + ", ".join(PLATFORMS) + ".")
    if "team_session_hours" in values and not 1 <= int(values["team_session_hours"]) <= 720:
        raise HTTPException(400, "Sign-in length must be from 1 to 720 hours.")
    if "lmstudio_models_dir" in values and values["lmstudio_models_dir"]:
        folder = str(values["lmstudio_models_dir"])
        if len(folder) > 1000 or "\n" in folder or "\r" in folder:
            raise HTTPException(400, "The LM Studio models folder must be one line.")
    if "catalog_feed_url" in values and values["catalog_feed_url"]:
        from urllib.parse import urlparse

        feed = str(values["catalog_feed_url"]).strip()
        parsed = urlparse(feed)
        if parsed.scheme != "https" or not parsed.netloc or len(feed) > 2048:
            raise HTTPException(400, "The catalog feed must be an https address.")
    if "checksum_max_retries" in values and not 0 <= int(values["checksum_max_retries"]) <= 10:
        raise HTTPException(400, "Checksum retries must be from 0 to 10.")
    if "post_queue_hook" in values and values["post_queue_hook"] not in {"none", "webhook_only", "custom_command", "shutdown_when_done"}:
        raise HTTPException(400, "Post-queue hook must be none, webhook_only, custom_command, or shutdown_when_done.")
    if "webhook_url" in values and values["webhook_url"]:
        from urllib.parse import urlparse

        parsed = urlparse(str(values["webhook_url"]).strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise HTTPException(400, "Webhook URL must be an http or https address.")
    if "post_queue_command" in values and values["post_queue_command"]:
        command = str(values["post_queue_command"])
        if len(command) > 500 or "\n" in command or "\r" in command:
            raise HTTPException(400, "Post-queue command must be a single line under 500 characters.")


def _hash_folder(app: FastAPI, rel: str) -> str:
    try:
        return resolve_under(app.state.state.base_dir, rel)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _save_custom(app: FastAPI, body: CustomIn, existing: dict | None) -> dict:
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "Enter a name.")
    known_suites = {int(row["n"]) for row in app.state.catalog.data.get("suites") or []}
    if body.suite not in known_suites:
        raise HTTPException(400, "Choose a suite from the catalog.")
    if body.tier not in ALLOWED_TIERS:
        raise HTTPException(400, "Tier must be core, crown, or opt.")
    if body.method not in ALLOWED_METHODS:
        raise HTTPException(400, METHOD_HELP)
    src = body.src.strip()
    if body.method in {"hf_snapshot", "hf_files", "git", "modelscope", "ollama"} and not src:
        raise HTTPException(400, "A repo id is required.")
    source_problem = _source_src_problem(body.method, src) or _civitai_problem(body.model_dump())
    if source_problem:
        raise HTTPException(400, source_problem)
    if body.repo_type not in REPO_TYPES:
        raise HTTPException(400, "Repo type must be model, dataset, or space.")
    problem = _argument_problem(src, body.download_url, body.include)
    if problem:
        raise HTTPException(400, problem)
    if body.method == "http" and not (body.download_url or src).startswith(("http://", "https://")):
        raise HTTPException(400, "A direct http(s) file URL is required.")
    if body.method == "http" and (body.download_url or src).startswith("http://") and not body.confirm_plain_http:
        raise HTTPException(
            409,
            {
                "plain_http": True,
                "message": PLAIN_HTTP_WARNING + " Save again to keep it anyway.",
            },
        )
    from app.categories import CATEGORY_IDS

    if body.category not in CATEGORY_IDS:
        raise HTTPException(400, "Choose a category.")
    pack_id = body.pack_id
    new_pack = (body.new_pack_title or "").strip()
    if not new_pack and pack_id:
        known = set(app.state.catalog.packs) | {pack["id"] for pack in app.state.custom.packs()}
        if pack_id not in known:
            raise HTTPException(400, "Pick an existing pack or create a new one.")
    payload = body.model_dump()
    payload["name"] = name
    payload["src"] = src
    payload["pack_id"] = pack_id
    payload["download_url"] = body.download_url or (src if body.method == "http" else None)
    if existing:
        payload["id"] = existing["id"]
        payload["created_at"] = existing.get("created_at")
    try:
        item = build_custom_item(payload, app.state.catalog.suite_dir(body.suite))
    except (KeyError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    from app.categories import assign_taxonomy

    item.update(assign_taxonomy(item))
    others = app.state.catalog.all_items(app.state.custom.items())
    duplicate = find_duplicate(others, item["method"], item["src"], item["include"])
    if duplicate and duplicate["id"] != item["id"] and not body.confirm_duplicate:
        raise HTTPException(
            409,
            {"message": f"Already in the archive as {duplicate['name']}.", "duplicate_of": duplicate["id"]},
        )
    if new_pack:
        pack = app.state.custom.add_pack(new_pack, body.suite)
        item["pack_id"] = pack["id"]
    if existing:
        saved = app.state.custom.replace_item(item["id"], item)
    else:
        saved = app.state.custom.add_item(item)
    if saved is None:
        raise HTTPException(404, "That custom item disappeared before it could be saved.")
    return saved


def _open_path(path: str) -> tuple[bool, str]:
    """Show a folder in the file manager. Never runs or opens a file itself."""
    try:
        target = Path(path)
        select = target.is_file()
        folder = str(target.parent if select else target)
        if sys.platform == "win32":
            argv = ["explorer", f"/select,{target}"] if select else ["explorer", folder]
        elif sys.platform == "darwin":
            argv = ["open", "-R", str(target)] if select else ["open", folder]
        else:
            argv = ["xdg-open", folder]
        subprocess.Popen(argv)  # noqa: S603
        return True, folder
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def _command_allowed(app: FastAPI) -> bool:
    """The custom post-queue command can only be turned on from this computer.

    Set "allow_post_queue_command": true in data/user_config.json to unlock it.
    """
    stored = read_json(app.state.config.user_config_path) or {}
    return stored.get("allow_post_queue_command") is True


def _guard_command_settings(app: FastAPI, values: dict) -> None:
    if _command_allowed(app):
        return
    current = app.state.state.settings()
    if values.get("post_queue_command_enabled") and not current.get("post_queue_command_enabled"):
        raise HTTPException(
            403,
            'The custom command is locked. Add "allow_post_queue_command": true to data/user_config.json on this computer to unlock it.',
        )
    if "post_queue_command" in values and (values["post_queue_command"] or "") != (current.get("post_queue_command") or ""):
        raise HTTPException(
            403,
            'The custom command is locked. Add "allow_post_queue_command": true to data/user_config.json on this computer to unlock it.',
        )


def _source_src_problem(method: str, src: str) -> str | None:
    """A ModelScope or Ollama src has to parse the same way a pasted one does."""
    from app.sources import modelscope, ollama
    from app.sources.multifile import SourceError

    try:
        if method == "modelscope" and modelscope.parse("modelscope:" + src) != src:
            return "A ModelScope repo id looks like org/name."
        if method == "ollama" and ollama.parse("ollama:" + src) != src:
            return "An Ollama model looks like library/name:tag."
    except SourceError as exc:
        return str(exc)
    return None


def _civitai_problem(item: dict) -> str | None:
    """A Civitai item is an https download from civitai.com with a hex sha256, or nothing."""
    import re

    source = item.get("source")
    if source in (None, ""):
        return None
    if source != "civitai":
        return "Unknown download source."
    from app.sources.civitai import DOWNLOAD

    url = str(item.get("download_url") or item.get("src") or "")
    if item.get("method") != "http" or not DOWNLOAD.fullmatch(url):
        return "A Civitai file must use a civitai.com download link."
    sha = item.get("sha256")
    if sha not in (None, "") and not re.fullmatch(r"[A-Fa-f0-9]{64}", str(sha)):
        return "The SHA256 must be 64 hex characters."
    name = item.get("file_name")
    if name not in (None, "") and (len(str(name)) > 200 or any(ch in str(name) for ch in "/\\")):
        return "The file name cannot contain a folder."
    return None


def _argument_problem(src: str, download_url: str | None, include: list[str]) -> str | None:
    """Catch values that a command-line tool would read as an option."""
    if src.startswith("-") or any(ch.isspace() for ch in src):
        return "The repo id or URL cannot start with a dash or contain spaces."
    if download_url and (download_url.startswith("-") or any(ch.isspace() for ch in download_url)):
        return "The download URL cannot start with a dash or contain spaces."
    for pattern in include or []:
        if not isinstance(pattern, str) or pattern.startswith("-") or "\n" in pattern:
            return "File patterns cannot start with a dash."
    return None


def _imported_item_problem(item: dict) -> str | None:
    """Apply the same checks to an imported custom item that a new one gets."""
    from app.categories import CATEGORY_IDS

    method = item.get("method")
    if method not in ALLOWED_METHODS:
        return METHOD_HELP
    if item.get("tier", "opt") not in ALLOWED_TIERS:
        return "Tier must be core, crown, or opt."
    if item.get("category", "custom") not in CATEGORY_IDS:
        return "Unknown category."
    src = str(item.get("src") or "").strip()
    url = item.get("download_url")
    if method in {"hf_snapshot", "hf_files", "git", "modelscope", "ollama"} and not src:
        return "A repo id is required."
    source_problem = _source_src_problem(str(method), src) or _civitai_problem(item)
    if source_problem:
        return source_problem
    if method == "http" and not str(url or src).startswith(("http://", "https://")):
        return "A direct http(s) file URL is required."
    include = item.get("include") or []
    if not isinstance(include, list):
        return "File patterns must be a list."
    if "repo_type" in item and item.get("repo_type") not in REPO_TYPES:
        return "Repo type must be model, dataset, or space."
    problem = _argument_problem(src, str(url) if url else None, include)
    if problem:
        return problem
    relpath = str(item.get("relpath") or "")
    if relpath.startswith(("/", "\\")) or ".." in relpath.replace("\\", "/").split("/") or ":" in relpath:
        return "The item's folder must stay inside the archive."
    return None
