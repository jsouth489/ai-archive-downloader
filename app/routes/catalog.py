"""The page itself and the read-only catalog views."""

from __future__ import annotations

from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response

from app import __version__
from app.api import STATIC, OverlapDismissIn, _command_allowed
from app.catalog import filter_items, item_status
from app.categories import CATEGORIES, SECTIONS, is_uncensored
from app.commands import default_shell, setup_text
from app.config import DEFAULT_BASE_DIR
from app.desktop import APP_ID
from app.license_summary import license_summary, to_json, to_markdown
from app.queue_manager import QueueError
from app.reports import license_rows, to_csv
from app.risk import item_risk, matches
from app.security import inject_token, should_inject_token
from app.team import LOOPBACK_CLIENTS
from app.util import license_group


def _with_archive(text: str | None, base_dir: str) -> str | None:
    """Catalog text says {archive} where the user's chosen folder goes."""
    return text.replace("{archive}", base_dir) if text else text


SECRET_SETTINGS = ("webhook_url", "post_queue_command", "catalog_feed_url")


def register(app: FastAPI) -> None:
    @app.get("/")
    def index(request: Request):
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        client = request.client.host if request.client else None
        token = app.state.api_token if should_inject_token(getattr(app.state, "team", None), client, request.headers) else ""
        return HTMLResponse(inject_token(html, token), headers={"Cache-Control": "no-store"})

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    @app.get("/api/health")
    def health(request: Request):
        """Says which app answers, so a second start can tell this app from anything else on the port."""
        body = {"ok": True, "app": APP_ID}
        if request.client and request.client.host in LOOPBACK_CLIENTS:
            body["version"] = __version__  # no need to tell the rest of the network
        return body

    @app.get("/api/meta")
    def meta():
        catalog = app.state.catalog
        groups = sorted({license_group(item["license"]) for item in catalog.items.values()})
        return {
            "suites": catalog.data["suites"],
            "warnings": catalog.data["warnings"],
            "unverified": catalog.data["unverified"],
            "dirs": catalog.data["dirs"],
            "folder_tree": _with_archive(catalog.data["folder_tree"], app.state.state.base_dir),
            "default_base_dir": DEFAULT_BASE_DIR,
            "license_groups": groups,
            "categories": [{"id": key, "label": label, "pill": pill} for key, label, pill in CATEGORIES],
            "sections": [{"id": key, "label": label} for key, label in SECTIONS],
            "setup": setup_text(catalog.data.get("setup_powershell"), app.state.state.base_dir),
            "shell": default_shell(),
            "post_queue_command_allowed": _command_allowed(app),
        }

    @app.get("/api/snapshot")
    def snapshot(request: Request):
        payload = app.state.queue.snapshot()
        who = getattr(request.state, "team_user", None)
        if who and who.get("role") != "admin":
            # A webhook address is a secret, and the post-queue command runs on this computer.
            settings = dict(payload.get("settings") or {})
            for key in SECRET_SETTINGS:
                if settings.get(key):
                    settings[key] = "(set, visible to admins)"
            payload["settings"] = settings
        payload["prereqs"] = app.state.prereqs.check()
        payload["token_set"] = app.state.tokens.is_set()
        payload["token_remembered"] = app.state.tokens.remembered()
        payload["civitai_token_set"] = app.state.civitai_tokens.is_set()
        payload["civitai_token_remembered"] = app.state.civitai_tokens.remembered()
        disk = dict(payload.get("disk") or {})
        disk["archive_space"] = app.state.archive_space.status(app.state.state.base_dir)
        payload["disk"] = disk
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
        risk: str | None = None,
        uncensored: str | None = None,
        quant: str | None = None,
        vram_max: float | None = None,
        tag: str | None = None,
        collection: str | None = None,
    ):
        from app.hardware import describe
        from app.hardware import matches as hardware_matches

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
            uncensored=uncensored,
            tag=tag,
        )
        favorites = set(app.state.lists.favorites())
        membership = app.state.lists.membership()
        if collection == "favorites":
            selected = [item for item in selected if item["id"] in favorites]
        elif collection and collection.startswith("tag:"):
            wanted = collection[4:]
            selected = [item for item in selected if wanted in (item.get("tags") or [])]
        elif collection:
            selected = [item for item in selected if collection in membership.get(item["id"], [])]
        rows = []
        for item in selected:
            record = records.get(item["id"])
            labels = item_risk(item, record)
            if risk and not matches(labels, risk):
                continue
            hardware = describe(item, record)
            if (quant or vram_max is not None) and not (hardware and hardware_matches(hardware, quant, vram_max)):
                continue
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
                    "second_opinion": (record or {}).get("second_opinion") or "",
                    "second_opinion_detail": (record or {}).get("second_opinion_detail") or "",
                    "risk": labels,
                    "tags": list(item.get("tags") or []),
                    "uncensored": is_uncensored(item),
                    "hardware": hardware,
                    "user_note": (record or {}).get("user_note") or "",
                    "user_tags": list((record or {}).get("user_tags") or []),
                    "latest_checked_at": (record or {}).get("latest_checked_at") or (record or {}).get("last_checked") or "",
                    "latest_updated_at": (record or {}).get("latest_updated_at") or (record or {}).get("last_updated") or "",
                    "latest_download_url": (record or {}).get("latest_download_url") or "",
                    "favorite": item["id"] in favorites,
                    "lists": list(membership.get(item["id"], [])),
                    "last_checked": (record or {}).get("last_checked") or (record or {}).get("latest_checked_at") or "",
                    "last_updated": (record or {}).get("last_updated") or (record or {}).get("latest_updated_at") or "",
                    "latest_version": (record or {}).get("latest_version") or "",
                    "latest_size": (record or {}).get("latest_size"),
                    "latest_message": (record or {}).get("latest_message") or "",
                    "disk_bytes": (record or {}).get("disk_bytes"),
                }
            )
        return {"items": rows, "count": len(rows)}

    @app.get("/api/overlap")
    def overlap(include_related: bool = True):
        from app.overlap import find_groups

        merged = app.state.catalog.all_items(app.state.custom.items())
        records = app.state.state.snapshot()["items"]
        groups = find_groups(merged, records, app.state.state.overlap_dismissed())
        if not include_related:
            groups = [group for group in groups if group["kind"] != "related"]
        return {
            "groups": groups,
            "count": len(groups),
            "extra_gb": round(sum(group["extra_gb"] for group in groups), 2),
            "dismissed": len(app.state.state.overlap_dismissed()),
        }

    @app.post("/api/overlap/dismiss")
    def dismiss_overlap(body: OverlapDismissIn):
        from app.overlap import pair_key

        known = {item["id"] for item in app.state.catalog.all_items(app.state.custom.items())}
        if body.a not in known or body.b not in known or body.a == body.b:
            raise HTTPException(404, "Pick two rows from the catalog.")
        key = pair_key(body.a, body.b)
        current = [pair for pair in app.state.state.overlap_dismissed() if pair != key]
        if not body.restore:
            current.append(key)
        app.state.state.set_overlap_dismissed(current)
        return {"pair": key, "dismissed": not body.restore}

    @app.get("/api/reports/licenses.csv")
    def license_report(scope: str = "archive"):
        if scope not in {"archive", "all"}:
            raise HTTPException(400, "scope must be archive or all.")
        records = app.state.state.snapshot()["items"]
        rows = license_rows(app.state.catalog.all_items(app.state.custom.items()), records, scope)
        name = "archive-licenses.csv" if scope == "archive" else "catalog-licenses.csv"
        return Response(
            to_csv(rows),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
        )

    @app.get("/api/reports/licenses.md")
    def license_summary_markdown(scope: str = "archive"):
        if scope not in {"archive", "all"}:
            raise HTTPException(400, "scope must be archive or all.")
        records = app.state.state.snapshot()["items"]
        summary = license_summary(app.state.catalog.all_items(app.state.custom.items()), records, scope)
        name = "archive-license-summary.md" if scope == "archive" else "catalog-license-summary.md"
        return Response(
            to_markdown(summary),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
        )

    @app.get("/api/reports/licenses.json")
    def license_summary_json(scope: str = "archive"):
        if scope not in {"archive", "all"}:
            raise HTTPException(400, "scope must be archive or all.")
        records = app.state.state.snapshot()["items"]
        summary = license_summary(app.state.catalog.all_items(app.state.custom.items()), records, scope)
        name = "archive-license-summary.json" if scope == "archive" else "catalog-license-summary.json"
        return Response(
            to_json(summary),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
        )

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

    @app.get("/api/setup/check")
    def setup_check_route(pack_id: str | None = None, starter_id: str | None = None, item_id: Annotated[list[str] | None, Query()] = None):
        from app.setup_check import setup_check
        from app.starter_packs import get_starter_pack, plan_starter_pack

        ids: list[str] = []
        if starter_id:
            starter = get_starter_pack(starter_id)
            if starter is None:
                raise HTTPException(404, "Unknown starter pack.")
            every = app.state.catalog.all_items(app.state.custom.items())
            ids.extend(plan_starter_pack(starter, every, app.state.state.snapshot()["items"], app.state.catalog.data.get("suites") or [])["download_ids"])
        if pack_id:
            try:
                ids.extend(app.state.queue.resolve_pack(pack_id))
            except QueueError as exc:
                raise HTTPException(404, exc.message) from exc
        ids.extend(item_id or [])
        lookup = {item["id"]: item for item in app.state.catalog.all_items(app.state.custom.items())}
        items = [lookup[i] for i in dict.fromkeys(ids) if i in lookup]
        records = app.state.state.snapshot()["items"]
        return setup_check(items, records, app.state.prereqs.check(), app.state.state.base_dir)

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
