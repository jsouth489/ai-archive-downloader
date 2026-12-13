"""Team mode: turn it on and off, sign in and out, manage users, read the audit log."""

from __future__ import annotations

import secrets

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel

from app.security import TOKEN_HEADER, is_proxied
from app.team import SESSION_COOKIE, TeamError


class EnableIn(BaseModel):
    username: str
    password: str


class LoginIn(BaseModel):
    username: str
    password: str


class UserIn(BaseModel):
    username: str
    password: str
    role: str = "viewer"


class UserPatch(BaseModel):
    role: str | None = None
    disabled: bool | None = None
    password: str | None = None


def _who(request: Request) -> dict:
    who = getattr(request.state, "team_user", None)
    if who:
        return who
    return {"actor": "owner", "role": "admin"}


def _client(request: Request) -> str:
    return request.client.host if request.client else ""


def _fail(exc: TeamError):
    raise HTTPException(exc.status, exc.message) from exc


def register(app: FastAPI) -> None:
    def audit(request: Request, action: str, target: str = "", detail: str = "", status: int = 200, actor: str | None = None, role: str | None = None) -> None:
        log = getattr(app.state, "audit", None)
        if log is None:
            return
        who = _who(request)
        log.write(actor if actor is not None else who["actor"], action, role=role if role is not None else who["role"], target=target, detail=detail,
                  client=_client(request), status=status)

    @app.get("/api/team/status")
    def team_status():
        return app.state.team.status()

    @app.get("/api/team")
    def team_info(request: Request):
        team = app.state.team
        who = _who(request)
        return {
            "enabled": team.enabled,
            "me": {"username": who["actor"], "role": who["role"]},
            "users": team.users() if who["role"] == "admin" else [],
            "session_hours": team.session_hours(),
        }

    @app.get("/api/team/me")
    def team_me(request: Request):
        who = _who(request)
        return {"username": who["actor"], "role": who["role"], "enabled": app.state.team.enabled}

    @app.post("/api/team/enable")
    def team_enable(body: EnableIn, request: Request):
        supplied = request.headers.get(TOKEN_HEADER, "")
        local = app.state.team.is_trusted_client(_client(request)) and not is_proxied(request.headers)
        if not supplied or not secrets.compare_digest(supplied, app.state.api_token) or not local:
            raise HTTPException(403, "Turn on team mode from the computer that runs the archive.")
        try:
            result = app.state.team.enable(body.username, body.password)
        except TeamError as exc:
            _fail(exc)
        audit(request, "team mode on", target=body.username.strip().lower(), actor="owner", role="admin")
        return result

    @app.post("/api/team/disable")
    def team_disable(request: Request):
        result = app.state.team.disable()
        audit(request, "team mode off")
        return result

    @app.post("/api/team/login")
    def team_login(body: LoginIn, request: Request, response: Response):
        try:
            session = app.state.team.login(body.username, body.password, _client(request))
        except TeamError as exc:
            audit(request, "sign-in failed", target=(body.username or "").strip().lower()[:64], detail=exc.message, status=exc.status, actor="", role="")
            _fail(exc)
        response.set_cookie(
            SESSION_COOKIE,
            session["token"],
            max_age=session["max_age"],
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
            path="/",
        )
        audit(request, "signed in", actor=session["username"], role=session["role"])
        return {"username": session["username"], "role": session["role"]}

    @app.post("/api/team/logout")
    def team_logout(request: Request, response: Response):
        token = request.cookies.get(SESSION_COOKIE)
        if token:
            app.state.team.logout(token)
        response.delete_cookie(SESSION_COOKIE, path="/", samesite="strict", httponly=True)
        return {"signed_out": True}

    @app.post("/api/team/users")
    def team_add_user(body: UserIn):
        try:
            return app.state.team.add_user(body.username, body.password, body.role)
        except TeamError as exc:
            _fail(exc)

    @app.patch("/api/team/users/{name}")
    def team_update_user(name: str, body: UserPatch):
        try:
            return app.state.team.update_user(name, role=body.role, disabled=body.disabled, password=body.password)
        except TeamError as exc:
            _fail(exc)

    @app.delete("/api/team/users/{name}")
    def team_delete_user(name: str):
        try:
            return app.state.team.delete_user(name)
        except TeamError as exc:
            _fail(exc)

    @app.get("/api/audit")
    def audit_read(limit: int = 100, offset: int = 0, actor: str = "", action: str = ""):
        return app.state.audit.read(limit=limit, offset=offset, actor=actor, action=action)

    @app.get("/api/audit/verify")
    def audit_verify():
        return app.state.audit.verify_chain()
