"""Guards for the local web UI.

The server listens on localhost, but any web page the user opens can still
send requests to it. Two checks close that gap:

* Host and Origin checks stop DNS rebinding, where an attacker's domain is
  pointed at 127.0.0.1 so that its page can read and drive this API.
* A per-launch token, injected into the served index.html and sent back in the
  ``X-Archive-Token`` header, stops other local pages and processes that never
  loaded the UI from calling the API.
"""

from __future__ import annotations

import os
import secrets
from urllib.parse import urlsplit

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

TOKEN_HEADER = "x-archive-token"  # noqa: S105 - a header name, not a secret
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
UNPROTECTED_PATHS = frozenset({"/api/health"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
AGENT_PATH_PREFIX = "/api/agent/"


def new_api_token() -> str:
    """Return the token for this launch, from AI_ARCHIVE_TOKEN or a fresh random one."""
    return os.environ.get("AI_ARCHIVE_TOKEN") or secrets.token_urlsafe(32)


def build_allowed_hosts(bind_host: str, extra: tuple[str, ...] | list[str] = ()) -> frozenset[str]:
    hosts = set(LOOPBACK_HOSTS)
    if bind_host and bind_host not in {"0.0.0.0", "::"}:  # noqa: S104 - comparing, not binding
        hosts.add(bind_host.strip("[]").lower())
    hosts.update(value.strip().strip("[]").lower() for value in extra if value and value.strip())
    env = os.environ.get("AI_ARCHIVE_ALLOWED_HOSTS", "")
    hosts.update(value.strip().strip("[]").lower() for value in env.split(",") if value.strip())
    return frozenset(hosts)


def host_name(value: str) -> str:
    """Return the host part of a Host header value, without the port."""
    value = (value or "").strip().lower()
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end > 0 else ""
    if value.count(":") == 1:
        return value.split(":", 1)[0]
    return value


def origin_host(origin: str) -> str | None:
    if not origin or origin == "null":
        return None
    parts = urlsplit(origin)
    if parts.scheme not in {"http", "https"}:
        return None
    return (parts.hostname or "").lower() or None


class LocalGuard:
    """ASGI middleware that enforces the Host, Origin and token checks."""

    def __init__(self, app: ASGIApp, allowed_hosts: frozenset[str], token: str, agent_token=None):
        self.app = app
        self.allowed_hosts = allowed_hosts
        self.token = token
        self.agent_token = agent_token  # a callable that returns the agent token, or None while agents are off

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        headers = {key.decode("latin-1").lower(): value.decode("latin-1") for key, value in scope.get("headers") or []}
        problem = self.check(scope.get("method", "GET"), scope.get("path", ""), headers)
        if problem:
            response = JSONResponse({"detail": problem}, status_code=403)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)

    def check(self, method: str, path: str, headers: dict[str, str]) -> str | None:
        if host_name(headers.get("host", "")) not in self.allowed_hosts:
            return "This address is not allowed. Open the archive at http://127.0.0.1 or http://localhost."
        origin = headers.get("origin")
        if origin is not None:
            host = origin_host(origin)
            if host not in self.allowed_hosts and not (method.upper() in SAFE_METHODS and origin == "null"):
                return "Requests from other sites are not allowed."
        if path.startswith("/api/") and path not in UNPROTECTED_PATHS:
            supplied = headers.get(TOKEN_HEADER, "")
            if supplied and secrets.compare_digest(supplied, self.token):
                return None
            if path.startswith(AGENT_PATH_PREFIX) and self.agent_token is not None:
                agent = self.agent_token()
                if agent and supplied and secrets.compare_digest(supplied, agent):
                    return None
                return "Agent access is off or the agent token is wrong. Turn on agent queueing in Settings."
            return "Missing or wrong archive token. Reload the page to get a fresh one."
        return None


def inject_token(html: str, token: str) -> str:
    """Put the launch token in a meta tag that app.js reads."""
    tag = f'<meta name="archive-token" content="{token}">'
    marker = '<meta charset="utf-8">'
    if marker in html:
        return html.replace(marker, marker + "\n  " + tag, 1)
    return html.replace("<head>", "<head>\n  " + tag, 1)
