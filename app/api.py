"""HTTP API for the local archive manager."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles


class NoStoreStatic(StaticFiles):
    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-store"
        return response
from pydantic import BaseModel, Field

from app.catalog import filter_items, item_status
from app.categories import CATEGORIES, SECTIONS, suggest_category
from app.fsbrowse import browse, make_subdir, native_folder_dialog
from app.latest import check_latest
from app.commands import display_command
from app.custom_items import build_custom_item, find_duplicate
from app.hashing import generate_sums, verify_sums
from app.metadata import MetadataError
from app.paths import join_path, resolve_under
from app.queue_manager import QueueError, SpaceRequired
from app.security import inject_token
from app.util import atomic_write_json, license_group, read_json

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"

ALLOWED_METHODS = {"hf_snapshot", "hf_files", "git", "http"}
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
    max_retries: int | None = None
    retry_base_seconds: float | None = None
    retry_cap_seconds: float | None = None
    http_engine: str | None = None
    updates_enabled: bool | None = None
    updates_interval_hours: int | None = None
    auto_verify_checksums: bool | None = None
    checksum_max_retries: int | None = None
    desktop_notifications: bool | None = None
    webhook_url: str | None = None
    post_queue_hook: str | None = None
    post_queue_command: str | None = None
    post_queue_command_enabled: bool | None = None
    shutdown_armed: bool | None = None


class BaseDirIn(BaseModel):
    path: str


class TokenIn(BaseModel):
    token: str = ""


class ManualIn(BaseModel):
    checked: bool


class HashIn(BaseModel):
    path: str


class BrowseQuery(BaseModel):
    path: str = ""
    name: str = ""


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


class BatchTextIn(BaseModel):
    text: str = ""
    suite: int = 1
    tier: str = "opt"
    category: str = "custom"
    pack_id: str | None = None
    new_pack_title: str | None = None
    queue: bool = False
    confirm_space: bool = False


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
    queue: bool = False
    confirm_space: bool = False


def register_routes(app: FastAPI) -> None:
    app.mount("/static", NoStoreStatic(directory=STATIC), name="static")

    @app.get("/")
    def index():
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(inject_token(html, app.state.api_token), headers={"Cache-Control": "no-store"})

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    @app.get("/api/health")
    def health():
        return {"ok": True}

    @app.get("/api/meta")
    def meta():
        catalog = app.state.catalog
        groups = sorted({license_group(item["license"]) for item in catalog.items.values()})
        return {
            "suites": catalog.data["suites"],
            "warnings": catalog.data["warnings"],
            "unverified": catalog.data["unverified"],
            "dirs": catalog.data["dirs"],
            "folder_tree": catalog.data["folder_tree"],
            "default_base_dir": catalog.data["default_base_dir"],
            "license_groups": groups,
            "categories": [{"id": key, "label": label, "pill": pill} for key, label, pill in CATEGORIES],
            "sections": [{"id": key, "label": label} for key, label in SECTIONS],
            "setup": catalog.data.get("setup_powershell"),
            "post_queue_command_allowed": _command_allowed(app),
        }

    @app.get("/api/snapshot")
    def snapshot():
        payload = app.state.queue.snapshot()
        payload["prereqs"] = app.state.prereqs.check()
        payload["token_set"] = app.state.tokens.is_set()
        return payload

    @app.get("/api/items")
    def items(
        suite: str | None = None,
        tier: str | None = None,
        status: str | None = None,
        license_name: str | None = None,
        category: str | None = None,
        maker: str | None = None,
        model: str | None = None,
        section: str | None = None,
        q: str | None = None,
    ):
        catalog = app.state.catalog
        custom_items = app.state.custom.items()
        records = app.state.state.snapshot()["items"]
        merged = catalog.all_items(custom_items)
        selected = filter_items(
            merged,
            records,
            suite=suite,
            tier=tier,
            status=status,
            license_name=license_name,
            category=category,
            maker=maker,
            model=model,
            section=section,
            q=q,
        )
        rows = []
        for item in selected:
            record = records.get(item["id"])
            rows.append(
                {
                    **item,
                    "license_group": license_group(item.get("license") or ""),
                    "status": item_status(item, record),
                    "bytes_done": int((record or {}).get("bytes_done") or 0),
                    "error": (record or {}).get("error"),
                    "checksum_status": (record or {}).get("checksum_status") or "",
                    "checksum_retries": int((record or {}).get("checksum_retries") or 0),
                    "pinned_revision": (record or {}).get("pinned_revision") or item.get("pinned_revision") or "",
                    "resolved_revision": (record or {}).get("resolved_revision") or "",
                    "upstream_revision": (record or {}).get("upstream_revision") or "",
                    "drift": bool((record or {}).get("drift")),
                }
            )
        return {"items": rows, "count": len(rows)}

    @app.get("/api/packs")
    def packs(category: str | None = None, suite: str | None = None, tier: str | None = None, maker: str | None = None):
        from app.categories import matches_maker

        rows = app.state.queue.snapshot()["packs"]
        items = {item["id"]: item for item in app.state.catalog.all_items(app.state.custom.items())}
        selected = []
        for pack in rows:
            members = [items[item_id] for item_id in pack.get("item_ids") or [] if item_id in items]
            if maker and maker not in {"all", ""} and not any(matches_maker(item, maker) for item in members):
                continue
            if category and category not in {"all", ""}:
                if category == "custom":
                    if not any(item.get("custom") for item in members):
                        continue
                elif not any(item.get("category") == category for item in members):
                    continue
            if suite and suite not in {"all", ""} and str(pack.get("suite") or "") != str(suite):
                continue
            if tier and tier not in {"all", ""} and not any(item.get("tier") == tier for item in members):
                continue
            selected.append(pack)
        return {"packs": selected}

    @app.post("/api/packs/{pack_id}/checksums")
    def pack_checksums(pack_id: str, compute_local: bool = False):
        try:
            ids = app.state.queue.resolve_pack(pack_id)
        except QueueError as exc:
            raise HTTPException(404, exc.message) from exc
        rows = []
        for item_id in ids:
            item = _require_item(app, item_id)
            rows.append(_checksum(app, item, compute_local))
        return {"pack_id": pack_id, "items": rows}

    @app.post("/api/items/{item_id}/checksum")
    def item_checksum(item_id: str, compute_local: bool = False):
        item = _require_item(app, item_id)
        return _checksum(app, item, compute_local)

    @app.get("/api/gated")
    def gated_items():
        rows = []
        for item in app.state.catalog.all_items(app.state.custom.items()):
            if not item.get("gated"):
                continue
            src = item.get("src") or ""
            page = src if src.startswith("http") else (f"https://huggingface.co/{src}" if "/" in src else "")
            rows.append({
                "id": item["id"],
                "name": item.get("name"),
                "src": src,
                "pack_id": item.get("pack_id"),
                "category": item.get("category"),
                "section": item.get("section"),
                "maker": item.get("maker"),
                "status": item_status(item, app.state.state.snapshot()["items"].get(item["id"])),
                "page_url": page,
            })
        return {
            "items": rows,
            "token_url": "https://huggingface.co/settings/tokens",
            "token_set": app.state.tokens.is_set(),
        }

    @app.post("/api/auth/verify")
    def verify_token():
        token = app.state.tokens.get()
        if not token:
            return {"ok": False, "message": "No token is set in this session."}
        fetch = getattr(app.state, "hf_whoami", None)
        try:
            if fetch:
                payload = fetch(token)
            else:
                from urllib.request import Request, urlopen
                request = Request("https://huggingface.co/api/whoami-v2", headers={"Authorization": f"Bearer {token}", "User-Agent": "offline-ai-archive/1.0"})
                with urlopen(request, timeout=20) as response:  # noqa: S310
                    payload = json.loads(response.read().decode())
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "message": f"Hugging Face did not accept the token ({exc.__class__.__name__})."}
        name = payload.get("name") or payload.get("fullname") or "account"
        return {"ok": True, "message": f"Token works for {name}.", "name": name}

    @app.get("/api/updates/status")
    def updates_status():
        return app.state.updater.status()

    @app.post("/api/updates/check")
    def updates_check():
        items = app.state.catalog.all_items(app.state.custom.items())
        return app.state.updater.check(items)

    @app.post("/api/updates/apply")
    def updates_apply(payload: dict):
        added = []
        for proposal in payload.get("items") or []:
            if not isinstance(proposal, dict) or not proposal.get("name") or not proposal.get("src"):
                continue
            body = CustomIn(
                name=proposal["name"],
                suite=int(proposal.get("suite") or 1),
                tier=proposal.get("tier") or "opt",
                method=proposal.get("method") or "hf_snapshot",
                src=proposal["src"],
                license=proposal.get("license") or "Unknown",
                note=proposal.get("note") or "Added from catalog update.",
                download_url=proposal.get("download_url"),
                category=proposal.get("category") or "open_weight_model",
                gb=proposal.get("gb"),
            )
            item = _save_custom(app, body, existing=None)
            item["maker"] = proposal.get("maker") or item.get("maker")
            item["section"] = proposal.get("section") or item.get("section")
            item["model_family"] = proposal.get("model_family") or proposal.get("name")
            item["added_from"] = proposal.get("origin") or "update"
            app.state.custom.replace_item(item["id"], item)
            added.append(item["id"])
        return {"added": added}

    @app.post("/api/queue")
    def queue_items(body: QueueIn):
        ids = list(body.item_ids)
        if body.pack_id:
            try:
                ids.extend(app.state.queue.resolve_pack(body.pack_id))
            except QueueError as exc:
                raise HTTPException(404, exc.message) from exc
        if not ids:
            raise HTTPException(400, "Choose an item or a pack to queue.")
        try:
            return app.state.queue.enqueue(ids, confirm_space=body.confirm_space, force=body.force)
        except SpaceRequired as exc:
            raise HTTPException(409, {"message": exc.preflight["message"], "preflight": exc.preflight}) from exc
        except QueueError as exc:
            raise HTTPException(400, exc.message) from exc

    @app.post("/api/queue/pause-all")
    def pause_all():
        app.state.queue.pause_all()
        return {"ok": True}

    @app.post("/api/queue/resume-all")
    def resume_all():
        app.state.queue.resume_all()
        return {"ok": True}

    @app.post("/api/queue/reorder")
    def reorder(body: ReorderIn):
        try:
            order = app.state.queue.reorder(body.id, body.direction)
        except QueueError as exc:
            raise HTTPException(400, exc.message) from exc
        return {"queue": order}

    @app.post("/api/items/{item_id}/pause")
    def pause_item(item_id: str):
        app.state.queue.pause(item_id)
        return {"ok": True}

    @app.post("/api/items/{item_id}/resume")
    def resume_item(item_id: str):
        app.state.queue.resume(item_id)
        return {"ok": True}

    @app.post("/api/items/{item_id}/cancel")
    def cancel_item(item_id: str):
        app.state.queue.cancel(item_id)
        return {"ok": True}

    @app.post("/api/items/{item_id}/retry")
    def retry_item(item_id: str):
        app.state.queue.retry(item_id)
        return {"ok": True}

    @app.post("/api/items/{item_id}/on-nas")
    def on_nas(item_id: str, body: OnNasIn):
        try:
            app.state.queue.mark_on_nas(item_id, body.enabled)
        except QueueError as exc:
            raise HTTPException(400, exc.message) from exc
        return {"ok": True}

    @app.get("/api/items/{item_id}/command")
    def command(item_id: str):
        item = dict(_require_item(app, item_id))
        record = app.state.state.snapshot()["items"].get(item_id) or {}
        if record.get("pinned_revision"):
            item["pinned_revision"] = record["pinned_revision"]
        return {"command": display_command(item, app.state.state.base_dir), "id": item_id}

    @app.get("/api/items/{item_id}/folder")
    def folder(item_id: str):
        item = _require_item(app, item_id)
        rel = item.get("relpath")
        if not rel:
            return {"path": app.state.state.base_dir, "relative": ""}
        return {"path": join_path(app.state.state.base_dir, rel), "relative": rel}

    @app.post("/api/items/{item_id}/open-folder")
    def open_folder(item_id: str):
        info = folder(item_id)
        ok, detail = _open_path(info["path"])
        return {"ok": ok, "path": info["path"], "detail": detail}

    @app.get("/api/items/{item_id}/logs")
    def logs(item_id: str):
        _require_item(app, item_id)
        return {"lines": app.state.queue.logs(item_id)}

    @app.post("/api/settings")
    def save_settings(body: SettingsIn):
        values = body.model_dump(exclude_none=True)
        _validate_settings(values)
        _guard_command_settings(app, values)
        return {"settings": app.state.queue.update_settings(values)}

    @app.post("/api/base-dir")
    def save_base(body: BaseDirIn):
        path = body.path.strip()
        if not path:
            raise HTTPException(400, "Enter a folder path.")
        app.state.state.set_base(path)
        app.state.custom.set_base(path)
        stored = read_json(app.state.config.user_config_path) or {}
        stored["base_dir"] = path
        atomic_write_json(app.state.config.user_config_path, stored)
        return {"base_dir": path, "warning": app.state.state.warning}

    @app.post("/api/auth/token")
    def set_token(body: TokenIn):
        app.state.tokens.set(body.token)
        app.state.prereqs.invalidate()
        return {"token_set": app.state.tokens.is_set()}

    @app.delete("/api/auth/token")
    def clear_token():
        app.state.tokens.clear()
        app.state.prereqs.invalidate()
        return {"token_set": False}

    @app.get("/api/prereqs")
    def prereqs():
        return app.state.prereqs.check(force=True)

    @app.post("/api/prereqs/install-hf")
    def install_hf():
        return app.state.prereqs.install_hf()

    @app.get("/api/prereqs/environment")
    def prereq_environment():
        from app.installers import detect_environment

        return detect_environment()

    @app.post("/api/prereqs/install")
    def install_tool(body: InstallIn):
        if body.tool not in {"hf", "git", "curl", "docker"}:
            raise HTTPException(400, "Choose hf, git, curl, or docker.")
        job = app.state.installer.start(body.tool)
        return job

    @app.get("/api/prereqs/jobs/{job_id}")
    def install_job(job_id: str):
        job = app.state.installer.get(job_id)
        if job is None:
            raise HTTPException(404, "That install job was not found.")
        if job.get("status") in {"finished", "failed", "needs_action"}:
            app.state.prereqs.invalidate()
        return job

    @app.get("/api/fs/browse")
    def fs_browse(path: str = "", q: str = ""):
        try:
            return browse(path, q, app.state.state.base_dir)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/fs/mkdir")
    def fs_mkdir(body: BrowseQuery):
        try:
            created = make_subdir(body.path, body.name)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"path": created}

    @app.post("/api/fs/native-picker")
    def fs_native():
        return native_folder_dialog()

    @app.post("/api/items/{item_id}/check-latest")
    def check_item_latest(item_id: str):
        item = _require_item(app, item_id)
        try:
            return check_latest(item, fetch=app.state.latest_fetch)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"Could not check the latest release: {exc}") from exc

    @app.get("/api/preflight")
    def preflight(pack_id: str | None = None, item_id: str | None = None):
        ids: list[str] = []
        if pack_id:
            try:
                ids.extend(app.state.queue.resolve_pack(pack_id))
            except QueueError as exc:
                raise HTTPException(404, exc.message) from exc
        if item_id:
            ids.append(item_id)
        return app.state.queue.preflight(ids)

    @app.post("/api/hash/generate")
    def hash_generate(body: HashIn):
        folder = _hash_folder(app, body.path)
        try:
            return generate_sums(Path(folder))
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(400, f"Could not hash that folder: {exc}") from exc

    @app.post("/api/hash/verify")
    def hash_verify(body: HashIn):
        folder = _hash_folder(app, body.path)
        try:
            return verify_sums(Path(folder))
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(400, f"Could not verify that folder: {exc}") from exc

    @app.get("/api/manual")
    def manual():
        checks = app.state.state.snapshot()["manual_checks"]
        rows = []
        for item in app.state.catalog.items.values():
            if item.get("method") != "manual":
                continue
            rows.append({**item, "checked": bool(checks.get(item["id"])), "license_group": license_group(item["license"])})
        return {"items": rows}

    @app.post("/api/manual/{item_id}")
    def set_manual(item_id: str, body: ManualIn):
        item = _require_item(app, item_id)
        if item.get("method") != "manual":
            raise HTTPException(400, "That item is downloaded by the queue, not checked off by hand.")
        app.state.state.set_manual(item_id, body.checked)
        return {"ok": True, "checked": body.checked}

    @app.get("/api/export")
    def export_state():
        state = app.state.state.snapshot()
        return {
            "exported_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
            "base_dir": app.state.state.base_dir,
            "settings": state["settings"],
            "items": state["items"],
            "queue": state["queue"],
            "manual_checks": state["manual_checks"],
            "presets": state["presets"],
            "custom_items": {
                "items": app.state.custom.items(),
                "packs": app.state.custom.packs(),
            },
        }

    @app.post("/api/import")
    def import_state(payload: dict):
        state = app.state.state
        if isinstance(payload.get("settings"), dict):
            values = {key: value for key, value in payload["settings"].items() if key in state.settings()}
            _validate_settings(values)
            _guard_command_settings(app, values)
            app.state.queue.update_settings(values)
        if isinstance(payload.get("manual_checks"), dict):
            state.data["manual_checks"] = {str(key): bool(value) for key, value in payload["manual_checks"].items()}
        if isinstance(payload.get("presets"), list):
            state.data["presets"] = [row for row in payload["presets"] if isinstance(row, dict) and row.get("name")]
        if isinstance(payload.get("items"), dict):
            for item_id, record in payload["items"].items():
                if not isinstance(record, dict):
                    continue
                current = state.record(str(item_id))
                for key in ("status", "bytes_done", "bytes_total", "error", "attempts", "on_nas", "auto_retry"):
                    if key in record:
                        current[key] = record[key]
        custom_payload = payload.get("custom_items")
        rejected: list[dict] = []
        if isinstance(custom_payload, dict):
            existing = {item["id"]: item for item in app.state.custom.items()}
            for item in custom_payload.get("items") or []:
                if not (isinstance(item, dict) and item.get("id") and item.get("custom")):
                    continue
                problem = _imported_item_problem(item)
                if problem:
                    rejected.append({"id": str(item.get("id")), "name": str(item.get("name") or ""), "reason": problem})
                    continue
                existing[item["id"]] = item
            app.state.custom.data["items"] = list(existing.values())
            known_packs = {pack["id"]: pack for pack in app.state.custom.packs()}
            for pack in custom_payload.get("packs") or []:
                if isinstance(pack, dict) and pack.get("id"):
                    known_packs[pack["id"]] = pack
            app.state.custom.data["packs"] = list(known_packs.values())
            app.state.custom.save()
        state.save()
        return {"ok": True, "rejected": rejected, "rejected_count": len(rejected)}

    @app.post("/api/presets")
    def save_preset(body: PresetIn):
        name = body.name.strip()
        if not name:
            raise HTTPException(400, "Name the preset.")
        return app.state.state.save_preset(name, body.item_ids)

    @app.post("/api/presets/apply")
    def apply_preset(body: ApplyPresetIn):
        presets = app.state.state.presets()
        match = next((row for row in presets if row.get("name") == body.name), None)
        if match is None:
            raise HTTPException(404, "No preset with that name.")
        try:
            return app.state.queue.enqueue(list(match.get("item_ids") or []), confirm_space=body.confirm_space)
        except SpaceRequired as exc:
            raise HTTPException(409, {"message": exc.preflight["message"], "preflight": exc.preflight}) from exc

    @app.post("/api/items/{item_id}/pin-revision")
    def pin_revision(item_id: str, body: PinIn):
        from app.revisions import is_revision

        _require_item(app, item_id)
        record = app.state.state.snapshot()["items"].get(item_id) or {}
        if body.pinned:
            revision = (body.revision or "").strip() or (record.get("resolved_revision") or "").strip()
            if not is_revision(revision):
                raise HTTPException(400, "Provide a commit SHA or image digest to pin, or download the item first so a resolved SHA is recorded.")
            app.state.state.update_record(item_id, pinned_revision=revision, drift=False)
        else:
            app.state.state.update_record(item_id, pinned_revision=None, drift=False)
        app.state.state.save()
        saved = app.state.state.snapshot()["items"].get(item_id) or {}
        return {
            "id": item_id,
            "pinned_revision": saved.get("pinned_revision") or "",
            "resolved_revision": saved.get("resolved_revision") or "",
            "drift": bool(saved.get("drift")),
        }

    @app.post("/api/revisions/check-drift")
    def check_drift(body: DriftIn):
        from app.revisions import baseline_revision, upstream_head

        catalog_items = app.state.catalog.all_items(app.state.custom.items())
        records = app.state.state.snapshot()["items"]
        if body.item_ids:
            selected = []
            for item_id in body.item_ids:
                item = _require_item(app, item_id)
                selected.append(item)
        else:
            selected = []
            for item in catalog_items:
                record = records.get(item["id"]) or {}
                if baseline_revision(item, record):
                    selected.append(item)
        fetch = app.state.checksum_fetch
        token = app.state.tokens.get()
        rows = []
        for item in selected:
            record = app.state.state.snapshot()["items"].get(item["id"]) or {}
            pinned = (record.get("pinned_revision") or item.get("pinned_revision") or "").strip()
            resolved = (record.get("resolved_revision") or "").strip()
            baseline = pinned or resolved
            if not baseline:
                rows.append(
                    {
                        "id": item["id"],
                        "name": item.get("name"),
                        "drift": False,
                        "baseline": "",
                        "upstream_revision": "",
                        "message": "No pinned or archived revision yet.",
                    }
                )
                continue
            upstream = upstream_head(item, fetch, token)
            upstream_sha = (upstream.get("sha") or "").strip()
            if not upstream_sha:
                rows.append(
                    {
                        "id": item["id"],
                        "name": item.get("name"),
                        "drift": False,
                        "baseline": baseline,
                        "pinned_revision": pinned,
                        "resolved_revision": resolved,
                        "upstream_revision": record.get("upstream_revision") or "",
                        "message": upstream.get("error") or "Upstream revision could not be read.",
                    }
                )
                continue
            drifted = upstream_sha != baseline
            app.state.state.update_record(item["id"], upstream_revision=upstream_sha, drift=drifted)
            message = "Upstream moved." if drifted else "Upstream matches the archived revision."
            rows.append(
                {
                    "id": item["id"],
                    "name": item.get("name"),
                    "drift": drifted,
                    "baseline": baseline,
                    "pinned_revision": pinned,
                    "resolved_revision": resolved,
                    "upstream_revision": upstream_sha,
                    "message": message,
                }
            )
        app.state.state.save()
        return {"items": rows, "drifted": sum(1 for row in rows if row.get("drift"))}

    @app.post("/api/manifest/export")
    def manifest_export():
        from app.manifest import export_manifest

        items = app.state.catalog.all_items(app.state.custom.items())
        records = app.state.state.snapshot()["items"]
        try:
            return export_manifest(app.state.state.base_dir, items, records)
        except OSError as exc:
            raise HTTPException(400, f"Could not write the archive manifest: {exc}") from exc

    @app.post("/api/manifest/verify")
    def manifest_verify():
        from app.manifest import verify_manifest

        try:
            return verify_manifest(app.state.state.base_dir)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(400, f"Could not verify the archive manifest: {exc}") from exc

    @app.post("/api/notifications/test")
    def test_notification():
        settings = app.state.state.settings()
        result = app.state.notifications.dispatch(
            settings,
            "test",
            {"message": "Test notification from Offline AI Archive."},
            run_hook=False,
        )
        return result

    @app.post("/api/custom/batch-inspect")
    def batch_inspect(body: BatchTextIn):
        from app.custom_items import inspect_batch_lines

        rows = inspect_batch_lines(body.text, app.state.meta.inspect, app.state.catalog.all_items(app.state.custom.items()))
        return {
            "lines": rows,
            "valid": sum(1 for row in rows if row["status"] == "valid"),
            "duplicate": sum(1 for row in rows if row["status"] == "duplicate"),
            "invalid": sum(1 for row in rows if row["status"] == "invalid"),
        }

    @app.post("/api/custom/batch")
    def batch_save(body: BatchTextIn):
        from app.custom_items import inspect_batch_lines

        if body.suite < 1 or body.suite > 10:
            raise HTTPException(400, "Suite must be 1 through 10.")
        if body.tier not in ALLOWED_TIERS:
            raise HTTPException(400, "Tier must be core, crown, or opt.")
        from app.categories import CATEGORY_IDS

        if body.category not in CATEGORY_IDS:
            raise HTTPException(400, "Choose a category.")
        rows = inspect_batch_lines(body.text, app.state.meta.inspect, app.state.catalog.all_items(app.state.custom.items()))
        saved = []
        for row in rows:
            if row["status"] != "valid" or not row.get("preview"):
                continue
            preview = row["preview"]
            method = preview.get("method") or "hf_snapshot"
            include = []
            if str(method).startswith("hf") and preview.get("preferred_file"):
                include = [preview["preferred_file"]]
                method = "hf_files"
            elif method == "hf_files":
                method = "hf_snapshot"
            if method not in ALLOWED_METHODS:
                row["status"] = "invalid"
                row["message"] = "That source cannot be queued from batch import."
                continue
            payload = CustomIn(
                name=str(preview.get("name") or "Custom repo"),
                suite=body.suite,
                tier=body.tier,
                method=method,
                src=str(preview.get("src") or ""),
                license=str(preview.get("license") or "Unknown"),
                note=str(preview.get("note") or "Added from batch import."),
                include=include,
                download_url=preview.get("download_url"),
                gated=bool(preview.get("gated")),
                estimated=bool(preview.get("estimated")),
                pack_id=body.pack_id,
                new_pack_title=body.new_pack_title if not saved else None,
                files=list(preview.get("files") or []),
                snapshot_bytes=preview.get("snapshot_bytes"),
                page_url=preview.get("page_url"),
                gb=preview.get("gb"),
                kind=preview.get("kind"),
                category=body.category,
                queue=False,
            )
            item = _save_custom(app, payload, existing=None)
            saved.append(item)
            row["saved_id"] = item["id"]
        queued = None
        if body.queue and saved:
            try:
                queued = app.state.queue.enqueue([item["id"] for item in saved], confirm_space=body.confirm_space)
            except SpaceRequired as exc:
                raise HTTPException(
                    409,
                    {
                        "message": exc.preflight["message"],
                        "preflight": exc.preflight,
                        "saved_ids": [item["id"] for item in saved],
                    },
                ) from exc
        return {
            "lines": rows,
            "saved": saved,
            "queued": queued,
            "valid": sum(1 for row in rows if row["status"] == "valid"),
            "duplicate": sum(1 for row in rows if row["status"] == "duplicate"),
            "invalid": sum(1 for row in rows if row["status"] == "invalid"),
        }

    @app.post("/api/custom/inspect")
    def inspect(body: InspectIn):
        try:
            return app.state.meta.inspect(body.query)
        except MetadataError as exc:
            raise HTTPException(400, exc.message) from exc

    @app.get("/api/custom")
    def list_custom():
        return {"items": app.state.custom.items(), "packs": app.state.custom.packs()}

    @app.post("/api/custom")
    def create_custom(body: CustomIn):
        item = _save_custom(app, body, existing=None)
        queued = None
        if body.queue:
            try:
                queued = app.state.queue.enqueue([item["id"]], confirm_space=body.confirm_space)
            except SpaceRequired as exc:
                raise HTTPException(409, {"message": exc.preflight["message"], "preflight": exc.preflight, "saved_id": item["id"]}) from exc
        return {"item": item, "queued": queued}

    @app.put("/api/custom/{item_id}")
    def update_custom(item_id: str, body: CustomIn):
        existing = app.state.custom.get(item_id)
        if existing is None:
            raise HTTPException(404, "That custom item is not in custom_items.json.")
        item = _save_custom(app, body, existing=existing)
        return {"item": item}

    @app.delete("/api/custom/{item_id}")
    def delete_custom(item_id: str):
        if app.state.custom.get(item_id) is None:
            raise HTTPException(404, "That custom item is not in custom_items.json.")
        app.state.queue.forget(item_id)
        app.state.custom.delete_item(item_id)
        return {"ok": True}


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
    if "max_retries" in values and not 0 <= int(values["max_retries"]) <= 20:
        raise HTTPException(400, "Retries must be from 0 to 20.")
    if "http_engine" in values and values["http_engine"] not in {"auto", "python", "curl"}:
        raise HTTPException(400, "HTTP engine must be auto, python, or curl.")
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
    if body.suite < 1 or body.suite > 10:
        raise HTTPException(400, "Suite must be 1 through 10.")
    if body.tier not in ALLOWED_TIERS:
        raise HTTPException(400, "Tier must be core, crown, or opt.")
    if body.method not in ALLOWED_METHODS:
        raise HTTPException(400, "Method must be a Hugging Face snapshot, Hugging Face files, git, or http.")
    src = body.src.strip()
    if body.method in {"hf_snapshot", "hf_files", "git"} and not src:
        raise HTTPException(400, "A repo id is required.")
    problem = _argument_problem(src, body.download_url, body.include)
    if problem:
        raise HTTPException(400, problem)
    if body.method == "http" and not (body.download_url or src).startswith(("http://", "https://")):
        raise HTTPException(400, "A direct http(s) file URL is required.")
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
        return "Method must be a Hugging Face snapshot, Hugging Face files, git, or http."
    if item.get("tier", "opt") not in ALLOWED_TIERS:
        return "Tier must be core, crown, or opt."
    if item.get("category", "custom") not in CATEGORY_IDS:
        return "Unknown category."
    src = str(item.get("src") or "").strip()
    url = item.get("download_url")
    if method in {"hf_snapshot", "hf_files", "git"} and not src:
        return "A repo id is required."
    if method == "http" and not str(url or src).startswith(("http://", "https://")):
        return "A direct http(s) file URL is required."
    include = item.get("include") or []
    if not isinstance(include, list):
        return "File patterns must be a list."
    problem = _argument_problem(src, str(url) if url else None, include)
    if problem:
        return problem
    relpath = str(item.get("relpath") or "")
    if relpath.startswith(("/", "\\")) or ".." in relpath.replace("\\", "/").split("/") or ":" in relpath:
        return "The item's folder must stay inside the archive."
    return None
