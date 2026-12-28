"""Settings, the archive folder, presets, alerts, and export and import."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import FastAPI, HTTPException

from app.api import ApplyPresetIn, BaseDirIn, PresetIn, SettingsIn, _guard_command_settings, _imported_item_problem, _validate_settings
from app.config import DEFAULT_SETTINGS
from app.fsbrowse import ensure_folder, normalize_folder_path
from app.item_meta import MetaError, clean_note, clean_tags
from app.policy import validate_policy
from app.queue_manager import SpaceRequired
from app.toolchain import url_override_problem
from app.util import atomic_write_json, read_json


def _same_types(values: dict) -> dict:
    """Keep imported settings only when they have the type the app expects, so a string
    like "false" cannot quietly turn a switch on."""
    kept = {}
    for key, value in values.items():
        default = DEFAULT_SETTINGS.get(key)
        if default is None or isinstance(default, dict):
            kept[key] = value
        elif isinstance(default, bool):
            if isinstance(value, bool):
                kept[key] = value
        elif isinstance(default, int | float):
            if isinstance(value, int | float) and not isinstance(value, bool):
                kept[key] = value
        elif isinstance(value, type(default)):
            kept[key] = value
    return kept


def register(app: FastAPI) -> None:
    @app.post("/api/settings")
    def save_settings(body: SettingsIn):
        values = body.model_dump(exclude_none=True)
        _validate_settings(values)
        _guard_command_settings(app, values)
        saved = app.state.queue.update_settings(values)
        app.state.agent.sync()
        return {"settings": saved}

    @app.post("/api/base-dir")
    def save_base(body: BaseDirIn):
        path = normalize_folder_path(body.path)
        if not path:
            raise HTTPException(400, "Enter a folder path.")
        try:
            path = ensure_folder(path)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        app.state.state.set_base(path)
        app.state.custom.set_base(path)
        app.state.lists.set_base(path)
        app.state.agent.sync()
        stored = read_json(app.state.config.user_config_path) or {}
        stored["base_dir"] = path
        atomic_write_json(app.state.config.user_config_path, stored)
        return {"base_dir": path, "warning": app.state.state.warning}

    @app.get("/api/export")
    def export_state():
        state = app.state.state.snapshot()
        return {
            "exported_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
            "base_dir": app.state.state.base_dir,
            "settings": state["settings"],
            "items": state["items"],
            "queue": state["queue"],
            "manual_checks": state["manual_checks"],
            "presets": state["presets"],
            "overlap_dismissed": state.get("overlap_dismissed") or [],
            "custom_items": {
                "items": app.state.custom.items(),
                "packs": app.state.custom.packs(),
            },
        }

    @app.post("/api/import")
    def import_state(payload: dict):
        state = app.state.state
        if isinstance(payload.get("settings"), dict):
            # An imported file can never turn on agent access; that takes the Settings switch.
            values = {key: value for key, value in payload["settings"].items() if key in state.settings() and key != "agent_queue_enabled"}
            values = _same_types(values)
            if "policy" in values:
                try:
                    values["policy"] = validate_policy(values["policy"])
                except ValueError as exc:
                    raise HTTPException(400, f"The imported policy is not valid: {exc}") from exc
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
                for key in ("captured_relpath", "captured_sha256", "captured_bytes", "captured_files"):
                    if key in record:
                        current[key] = record[key]
                try:
                    if "user_note" in record:
                        current["user_note"] = clean_note(record["user_note"]) or None
                    if "user_tags" in record:
                        current["user_tags"] = clean_tags(record["user_tags"]) or None
                except MetaError:
                    pass  # a bad note or tag list in an old file is skipped, the rest still imports
                if "url_override" in record and not url_override_problem(record["url_override"]):
                    current["url_override"] = record["url_override"] or None
        if isinstance(payload.get("overlap_dismissed"), list):
            state.set_overlap_dismissed(state.overlap_dismissed() + payload["overlap_dismissed"])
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
