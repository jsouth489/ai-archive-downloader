"""Prerequisites, folder browsing, catalog updates and the Hugging Face and Civitai tokens."""

from __future__ import annotations

import json

from fastapi import FastAPI, HTTPException, Request

from app.api import BrowseQuery, CustomIn, InstallIn, NativePickerIn, TokenIn, _save_custom
from app.fsbrowse import browse, ensure_folder, make_subdir, native_folder_dialog
from app.security import is_proxied


def register(app: FastAPI) -> None:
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
                with urlopen(request, timeout=20) as response:  # noqa: S310  # nosec B310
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

    @app.get("/api/update-watch")
    def update_watch_status():
        status = app.state.update_watch.status()
        updater = app.state.updater.status()
        status["catalog_checked_at"] = updater.get("checked_at") or ""
        return status

    @app.post("/api/update-watch/run")
    def update_watch_run():
        return app.state.update_watch.run_once()

    @app.post("/api/updates/apply")
    def updates_apply(payload: dict):
        added = []
        skipped = []
        errors = []
        for proposal in payload.get("items") or []:
            if not isinstance(proposal, dict) or not proposal.get("name") or not proposal.get("src"):
                skipped.append({
                    "name": (proposal or {}).get("name") if isinstance(proposal, dict) else "",
                    "reason": "The update row is missing a name or source.",
                })
                continue
            name = str(proposal["name"])
            method = proposal.get("method") or "hf_snapshot"
            download_url = proposal.get("download_url")
            if method == "http" and not str(download_url or "").startswith(("http://", "https://")):
                skipped.append({
                    "name": name,
                    "src": proposal["src"],
                    "reason": "This find is a release page, not a file download. Add it from Add model if you want it.",
                })
                continue
            body = CustomIn(
                name=name,
                suite=int(proposal.get("suite") or 1),
                tier=proposal.get("tier") or "opt",
                method=method,
                src=proposal["src"],
                license=proposal.get("license") or "Unknown",
                note=proposal.get("note") or "Added from catalog update.",
                download_url=download_url,
                category=proposal.get("category") or "open_weight_model",
                gb=proposal.get("gb"),
            )
            try:
                item = _save_custom(app, body, existing=None)
            except HTTPException as exc:
                detail = exc.detail
                if isinstance(detail, dict) and detail.get("plain_http"):
                    skipped.append({"name": name, "src": proposal["src"], "reason": "Plain http downloads are not added from a catalog update."})
                    continue
                if isinstance(detail, dict) and detail.get("duplicate_of"):
                    skipped.append({"name": name, "src": proposal["src"], "reason": str(detail.get("message") or "Already in the catalog.")})
                    continue
                reason = detail if isinstance(detail, str) else (detail.get("message") if isinstance(detail, dict) else "Could not add this item.")
                errors.append({"name": name, "src": proposal["src"], "reason": str(reason)})
                continue
            item["maker"] = proposal.get("maker") or item.get("maker")
            item["section"] = proposal.get("section") or item.get("section")
            item["model_family"] = proposal.get("model_family") or proposal.get("name")
            item["added_from"] = proposal.get("origin") or "update"
            app.state.custom.replace_item(item["id"], item)
            added.append(item["id"])
        return {"ok": not errors, "added": added, "skipped": skipped, "errors": errors, "added_count": len(added)}

    def token_store(provider: str):
        if provider == "hf":
            return app.state.tokens
        if provider == "civitai":
            return app.state.civitai_tokens
        raise HTTPException(400, "Provider must be hf or civitai.")

    @app.post("/api/auth/token")
    def set_token(body: TokenIn):
        store = token_store(body.provider)
        try:
            store.set(body.token, remember=body.remember)
        except OSError as exc:
            store.set(body.token)
            app.state.prereqs.invalidate()
            raise HTTPException(500, f"The token is set for this session but could not be saved: {exc}") from exc
        app.state.prereqs.invalidate()
        return {"provider": body.provider, "token_set": store.is_set(), "remembered": store.remembered()}

    @app.delete("/api/auth/token")
    def clear_token(provider: str = "hf"):
        token_store(provider).clear()
        app.state.prereqs.invalidate()
        return {"provider": provider, "token_set": False, "remembered": False}

    @app.get("/api/app/update")
    def app_update_status():
        return app.state.app_update.status()

    @app.post("/api/app/update/check")
    def app_update_check():
        return app.state.app_update.check()

    @app.post("/api/app/update/download")
    def app_update_download():
        return app.state.app_update.download()

    @app.post("/api/app/show")
    def show_app(request: Request):
        host = request.client.host if request.client else ""
        if host not in {"127.0.0.1", "::1", "localhost", "testclient"} and not str(host).startswith("127."):
            raise HTTPException(403, "The desktop window can only be shown from this computer.")
        from app.window import focus_window

        return {"ok": focus_window()}

    @app.post("/api/app/quit")
    def quit_app(request: Request):
        from fastapi import BackgroundTasks

        host = request.client.host if request.client else ""
        if host not in {"127.0.0.1", "::1", "localhost", "testclient"} and not str(host).startswith("127."):
            raise HTTPException(403, "The app can only be quit from this computer.")
        server = getattr(app.state, "uvicorn_server", None)
        if server is not None:
            server.should_exit = True

        def stop():
            from app.window import shutdown_runtime

            shutdown_runtime(timeout=3.0, force=True, destroy_window=True)

        # TestClient runs background tasks before returning; a live server stops after the response.
        request.state.quit_stop = stop
        stop_later = BackgroundTasks()
        stop_later.add_task(stop)
        from fastapi.responses import JSONResponse

        return JSONResponse({"ok": True, "message": "Stopping Offline AI Archive."}, background=stop_later)

    @app.post("/api/app/open-browser")
    def open_app_browser():
        from app.agent_access import local_url
        from app.window import open_in_browser

        url = local_url(app.state.config.host, app.state.config.port)
        open_in_browser(url)
        return {"ok": True, "url": url}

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
        if body.tool not in {"hf", "git", "git_lfs", "curl", "docker", "aria2", "par2"}:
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

    @app.post("/api/fs/ensure")
    def fs_ensure(body: BrowseQuery):
        try:
            created = ensure_folder(body.path)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"path": created}

    @app.post("/api/fs/native-picker")
    async def fs_native(request: Request):
        path = ""
        title = ""
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001 - an empty POST from the page is allowed
            payload = None
        if isinstance(payload, dict):
            body = NativePickerIn.model_validate(payload)
            path = body.path
            title = body.title
        headers = {key.lower(): value for key, value in request.headers.items()}
        host = request.client.host if request.client else None
        return native_folder_dialog(path, title, client_host=host, proxied=is_proxied(headers))
