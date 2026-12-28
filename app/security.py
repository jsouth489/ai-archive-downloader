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

import ipaddress
import os
import secrets
from urllib.parse import urlsplit

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

TOKEN_HEADER = "x-archive-token"  # noqa: S105 - a header name, not a secret
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
UNPROTECTED_PATHS = frozenset({"/api/health", "/api/app/show"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
AGENT_PATH_PREFIX = "/api/agent/"
SESSION_COOKIE = "archive_session"


def new_api_token() -> str:
    """Return the token for this launch, from AI_ARCHIVE_TOKEN or a fresh random one."""
    return os.environ.get("AI_ARCHIVE_TOKEN") or secrets.token_urlsafe(32)


def build_allowed_hosts(bind_host: str, extra: tuple[str, ...] | list[str] = ()) -> frozenset[str]:
    hosts = set(LOOPBACK_HOSTS)
    if bind_host and bind_host not in {"0.0.0.0", "::"}:  # noqa: S104  # nosec B104
        hosts.add(bind_host.strip("[]").lower())
    hosts.update(value.strip().strip("[]").lower() for value in extra if value and value.strip())
    env = os.environ.get("AI_ARCHIVE_ALLOWED_HOSTS", "")
    hosts.update(value.strip().strip("[]").lower() for value in env.split(",") if value.strip())
    return frozenset(hosts)


def parse_networks(values) -> tuple:
    nets = []
    for value in values or ():
        value = str(value).strip()
        if not value:
            continue
        try:
            nets.append(ipaddress.ip_network(value, strict=False))
        except ValueError:
            continue  # a bad entry is ignored rather than opening the app
    return tuple(nets)


def default_gateway(route_file: str = "/proc/net/route") -> str | None:
    """The container's default gateway on Linux. Docker relays a published port from there."""
    try:
        with open(route_file, encoding="ascii") as handle:
            next(handle, None)
            for line in handle:
                fields = line.split()
                if len(fields) > 2 and fields[1] == "00000000":
                    return str(ipaddress.IPv4Address(bytes.fromhex(fields[2])[::-1]))
    except (OSError, ValueError):
        return None
    return None


def trusted_client_networks(env: dict | None = None) -> tuple:
    """Extra callers the app answers while network access is off, from AI_ARCHIVE_TRUSTED_CLIENTS.

    A comma-separated list of addresses or networks. The word ``gateway`` stands for this
    container's default gateway, which is where Docker relays a port published on 127.0.0.1.
    """
    env = os.environ if env is None else env
    values = []
    for value in str(env.get("AI_ARCHIVE_TRUSTED_CLIENTS", "")).split(","):
        value = value.strip()
        if value.lower() == "gateway":
            gateway = default_gateway()
            if gateway:
                values.append(gateway)
        elif value:
            values.append(value)
    return parse_networks(values)


def network_allowed(env: dict | None = None) -> bool:
    env = os.environ if env is None else env
    return env.get("AI_ARCHIVE_ALLOW_NETWORK") == "1"


def client_problem(client: str | None, headers: dict[str, str], allow_network: bool, trusted: tuple = ()) -> str | None:
    """Refuse callers that are not on this computer while network access is off.

    The Host header is the caller's own words, so it says nothing about where the caller is.
    The connection's address does. Callers without an IP address (a Unix socket, a test
    client) are on this computer by definition.
    """
    if allow_network:
        return None
    if is_proxied(headers):
        return (
            "This request came through a proxy, and network access is off. Start the app with "
            "--allow-network and turn on team mode to use it from other computers."
        )
    if not client:
        return None
    try:
        address = ipaddress.ip_address(client.split("%", 1)[0])
    except ValueError:
        return None
    if address.is_loopback or getattr(address, "ipv4_mapped", None) and address.ipv4_mapped.is_loopback:
        return None
    if any(address in net for net in trusted):
        return None
    return (
        "This archive only answers the computer it runs on. Start it with --allow-network "
        "and turn on team mode to use it from other computers."
    )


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
    """ASGI middleware that enforces the Host, Origin and token checks.

    While team mode is on (``app.state.team`` is a TeamService whose ``enabled`` is
    true), API calls also pass with a signed-in session cookie, each request is
    checked against the role table in app.team, and every change is written to the
    audit log (``app.state.audit``). The launch token then works only from this
    computer. While team mode is off, nothing here changes.
    """

    def __init__(self, app: ASGIApp, allowed_hosts: frozenset[str], token: str, agent_token=None, allow_network: bool = False, trusted_clients: tuple = ()):
        self.app = app
        self.allowed_hosts = allowed_hosts
        self.token = token
        self.agent_token = agent_token  # a callable that returns the agent token, or None while agents are off
        self.allow_network = allow_network
        self.trusted_clients = trusted_clients

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        headers = {key.decode("latin-1").lower(): value.decode("latin-1") for key, value in scope.get("headers") or []}
        method = scope.get("method", "GET")
        path = scope.get("path", "")
        team = _team_of(scope)
        if team is not None and team.enabled:
            await self._team_call(team, scope, receive, send, method, path, headers)
            return
        problem = client_problem(_client_host(scope), headers, self.allow_network, self.trusted_clients) or self.check(method, path, headers)
        if problem:
            response = JSONResponse({"detail": problem}, status_code=403)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)

    def check(self, method: str, path: str, headers: dict[str, str]) -> str | None:
        problem = self.check_site(method, headers)
        if problem:
            return problem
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

    def check_site(self, method: str, headers: dict[str, str]) -> str | None:
        if host_name(headers.get("host", "")) not in self.allowed_hosts:
            return "This address is not allowed. Open the archive at http://127.0.0.1 or http://localhost."
        origin = headers.get("origin")
        if origin is not None:
            host = origin_host(origin)
            if host not in self.allowed_hosts and not (method.upper() in SAFE_METHODS and origin == "null"):
                return "Requests from other sites are not allowed."
        return None

    def identify(self, team, scope: Scope, method: str, path: str, headers: dict[str, str]) -> tuple[dict | None, str | None, int]:
        """Who is calling in team mode: (who, problem, status). ``who`` has actor and role."""
        from app.team import role_for  # noqa: PLC0415 - keeps this module importable on its own

        problem = self.check_site(method, headers)
        if problem:
            return None, problem, 403
        needed = role_for(method, path)
        client = _client_host(scope)
        local = team.is_trusted_client(client) and not is_proxied(headers)
        supplied = headers.get(TOKEN_HEADER, "")
        if supplied and secrets.compare_digest(supplied, self.token):
            if local:
                return {"actor": "owner", "role": "admin"}, None, 200
            return None, "The launch token works only on the computer that runs the archive. Sign in instead.", 403
        if path.startswith(AGENT_PATH_PREFIX) and self.agent_token is not None:
            agent = self.agent_token()
            if agent and supplied and secrets.compare_digest(supplied, agent) and local:
                return {"actor": "agent", "role": "operator"}, None, 200
        if needed is None:
            return {"actor": "", "role": ""}, None, 200
        session = team.session(_cookie(headers, SESSION_COOKIE))
        if session is None:
            return None, "Sign in to use the archive.", 401
        from app.team import allows  # noqa: PLC0415

        if method.upper() not in SAFE_METHODS and origin_host(headers.get("origin", "")) not in self.allowed_hosts:
            # SameSite=Strict already keeps the cookie off other sites; this also needs the page's own Origin.
            return None, "Changes need to come from the archive page itself.", 403
        if not allows(session["role"], needed):
            return None, f"Your role ({session['role']}) cannot do this. Ask an admin.", 403
        return {"actor": session["username"], "role": session["role"]}, None, 200

    async def _team_call(self, team, scope: Scope, receive: Receive, send: Send, method: str, path: str, headers: dict[str, str]) -> None:
        who, problem, status = self.identify(team, scope, method, path, headers)
        audit = _audit_of(scope)
        mutating = method.upper() not in SAFE_METHODS and path.startswith("/api/")
        client = _client_host(scope) or ""
        if problem:
            if audit is not None and (mutating or status == 403):
                audit.write("", f"{method} {path}", detail=f"refused: {problem}", client=client, status=status)
            response = JSONResponse({"detail": problem}, status_code=status)
            await response(scope, receive, send)
            return
        scope.setdefault("state", {})["team_user"] = who
        if not mutating or audit is None or path == "/api/team/login":
            await self.app(scope, receive, send)
            return
        seen = {"status": 0}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                seen["status"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            audit.write(who["actor"], f"{method} {path}", role=who["role"], client=client, status=seen["status"] or 500)


def _team_of(scope: Scope):
    app = scope.get("app")
    state = getattr(app, "state", None)
    return getattr(state, "team", None) if state is not None else None


def _audit_of(scope: Scope):
    app = scope.get("app")
    state = getattr(app, "state", None)
    return getattr(state, "audit", None) if state is not None else None


def _client_host(scope: Scope) -> str | None:
    client = scope.get("client")
    return client[0] if client else None


def _cookie(headers: dict[str, str], name: str) -> str | None:
    raw = headers.get("cookie", "")
    for part in raw.split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value or None
    return None


PROXY_HEADERS = ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip", "x-client-ip", "true-client-ip", "cf-connecting-ip")


def is_proxied(headers) -> bool:
    """True when a reverse proxy relayed the request, so a loopback address says nothing about the caller."""
    return any(headers.get(name) for name in PROXY_HEADERS)


def should_inject_token(team, client_host: str | None, headers=None) -> bool:
    """Put the launch token in the page only for this computer while team mode is on."""
    if team is None or not getattr(team, "enabled", False):
        return True
    if headers is not None and is_proxied(headers):
        return False
    return team.is_trusted_client(client_host)


def inject_token(html: str, token: str) -> str:
    """Put the launch token in a meta tag that app.js reads."""
    tag = f'<meta name="archive-token" content="{token}">'
    marker = '<meta charset="utf-8">'
    if marker in html:
        return html.replace(marker, marker + "\n  " + tag, 1)
    return html.replace("<head>", "<head>\n  " + tag, 1)
