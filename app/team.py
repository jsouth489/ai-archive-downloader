"""Optional team mode: named users, roles and sign-in sessions.

Team mode is off until the local owner turns it on from this computer (a request
that carries the launch token). Turning it on creates the first admin. While it is
on, other people can sign in from the network with a user name and password, and
each signed-in request is checked against a role:

* viewer reads everything that is not sensitive, and changes nothing.
* operator can also queue, pause, resume and cancel downloads, and run checks,
  scans and exports.
* admin can do everything, including settings, users, policy, the license and
  turning team mode off.

Users live in data/team.json (mode 0600). Passwords are stored as scrypt hashes
with a random salt. Sessions live only in memory, so a restart signs everyone out.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from app.util import read_json

TEAM_FILE = "team.json"
SESSION_COOKIE = "archive_session"
ROLES = ("viewer", "operator", "admin")
RANK = {role: index + 1 for index, role in enumerate(ROLES)}
SCRYPT = {"n": 2**14, "r": 8, "p": 1}
SALT_BYTES = 16
MIN_PASSWORD = 10
MAX_PASSWORD = 1024
USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{1,31}$")
MAX_FAILURES = 5
LOCKOUT_SECONDS = 60
DEFAULT_SESSION_HOURS = 12
LOOPBACK_CLIENTS = frozenset({"127.0.0.1", "::1", "localhost"})

# Paths anyone may call while team mode is on, so the sign-in page works.
PUBLIC_PATHS = frozenset({"/api/health", "/api/app/show", "/api/team/status", "/api/team/login"})
# Signed-in users of any role.
ANY_ROLE_PATHS = frozenset({"/api/team/logout", "/api/team/me"})
# Reads that only an admin may make: they show settings, the filesystem or the audit trail.
ADMIN_READS = (
    re.compile(r"^/api/export$"),
    re.compile(r"^/api/audit(/.*)?$"),
    re.compile(r"^/api/fs/"),
    re.compile(r"^/api/license(/.*)?$"),
)
# Changes an operator may make. Anything that is not listed needs an admin.
OPERATOR_WRITES = (
    re.compile(r"^/api/queue(/(pause-all|resume-all|reorder))?$"),
    re.compile(r"^/api/items/[^/]+/(pause|resume|retry|cancel|checksum|check-latest|diff|apply-update|scan|on-nas|meta)$"),
    re.compile(r"^/api/packs/[^/]+/checksums$"),
    re.compile(r"^/api/(hash|manifest)/(generate|verify|export|smoke)$"),
    re.compile(r"^/api/manifest/export/(start|cancel)$"),
    re.compile(r"^/api/(drift-watch/run|revisions/check-drift|updates/check|presets/apply|search/rebuild)$"),
    re.compile(r"^/api/manual/[^/]+$"),
    re.compile(r"^/api/parity/(build|repair)$"),
    re.compile(r"^/api/app/update/(check|download)$"),
    re.compile(r"^/api/(refresh|refresh/cancel|auto-refresh/run|drill|compliance/export)$"),
    re.compile(r"^/api/runtimes/server/(start|stop)$"),
    re.compile(r"^/api/(bom|aibom|attestations?|proof|planner|plan|starter-packs)(/[^/]+)*/(export|verify|scan|build|plan|check)$"),
    re.compile(r"^/api/(planner|plan)$"),
    re.compile(r"^/api/(planner/queue|starter-packs/[^/]+/queue|drive-recipes/[^/]+/plan|policy/check|update-watch/run|restore/drill|transfer/verify)$"),
    re.compile(r"^/api/favorites/[^/]+$"),
    re.compile(r"^/api/lists(/import|/[^/]+(/(items|queue|plan))?)?$"),
)
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class TeamError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def _now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(SALT_BYTES)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, dklen=32, maxmem=64 * 1024 * 1024, **SCRYPT)
    return f"scrypt${SCRYPT['n']}${SCRYPT['r']}${SCRYPT['p']}${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_hex, digest_hex = stored.split("$")
        if scheme != "scrypt":
            return False
        digest = hashlib.scrypt(
            password.encode("utf-8"), salt=bytes.fromhex(salt_hex), n=int(n), r=int(r), p=int(p), dklen=len(digest_hex) // 2, maxmem=64 * 1024 * 1024
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


def role_for(method: str, path: str) -> str | None:
    """The lowest role that may make this request, or None when no sign-in is needed."""
    method = (method or "GET").upper()
    if path in PUBLIC_PATHS or not path.startswith("/api/"):
        return None
    if path in ANY_ROLE_PATHS:
        return "viewer"
    if method in SAFE_METHODS:
        if any(pattern.match(path) for pattern in ADMIN_READS):
            return "admin"
        return "viewer"
    if any(pattern.match(path) for pattern in OPERATOR_WRITES):
        return "operator"
    return "admin"


def allows(role: str, needed: str | None) -> bool:
    if needed is None:
        return True
    return RANK.get(role, 0) >= RANK[needed]


def _check_password_rules(password: str) -> None:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD:
        raise TeamError(f"Use a password of at least {MIN_PASSWORD} characters.")
    if len(password) > MAX_PASSWORD:
        raise TeamError("That password is too long.")


def _check_username(username: str) -> str:
    name = (username or "").strip().lower()
    if not USERNAME.match(name):
        raise TeamError("User names are 2 to 32 lowercase letters, digits, dots, dashes or underscores.")
    return name


def _check_role(role: str) -> str:
    if role not in ROLES:
        raise TeamError("Role must be viewer, operator or admin.")
    return role


class TeamService:
    def __init__(self, data_dir: str | os.PathLike, settings=None, clock=time.time, trusted_clients=LOOPBACK_CLIENTS):
        self.path = Path(data_dir) / TEAM_FILE
        self.settings = settings or (lambda: {})
        self.clock = clock
        self.trusted_clients = frozenset(trusted_clients)
        self._lock = threading.RLock()
        self._sessions: dict[str, dict] = {}
        self._failures: dict[str, list[float]] = {}
        self._data = self._load()

    def _dummy_hash(self) -> str:
        if not hasattr(self, "_dummy"):
            self._dummy = hash_password(secrets.token_urlsafe(16))
        return self._dummy

    # storage
    def _load(self) -> dict:
        try:
            data = read_json(self.path) or {}
        except ValueError:
            data = {}
        users = data.get("users") if isinstance(data.get("users"), dict) else {}
        return {"enabled": bool(data.get("enabled")) and bool(users), "users": users, "enabled_at": data.get("enabled_at") or ""}

    def _save(self) -> None:
        import json

        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        if tmp.exists():
            tmp.unlink()
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(self._data, indent=2) + "\n")
        os.replace(tmp, self.path)

    # state
    @property
    def enabled(self) -> bool:
        return bool(self._data.get("enabled"))

    def is_trusted_client(self, client_host: str | None) -> bool:
        return (client_host or "") in self.trusted_clients

    def session_hours(self) -> float:
        try:
            hours = float(self.settings().get("team_session_hours", DEFAULT_SESSION_HOURS))
        except (TypeError, ValueError):
            hours = DEFAULT_SESSION_HOURS
        return max(0.25, min(hours, 24 * 30))

    def _public_user(self, name: str, user: dict) -> dict:
        return {"username": name, "role": user.get("role"), "created": user.get("created") or "", "disabled": bool(user.get("disabled"))}

    def users(self) -> list[dict]:
        with self._lock:
            return [self._public_user(name, user) for name, user in sorted(self._data["users"].items())]

    def status(self) -> dict:
        return {"enabled": self.enabled}

    def _admins(self, exclude: str = "") -> int:
        return sum(1 for name, user in self._data["users"].items() if name != exclude and user.get("role") == "admin" and not user.get("disabled"))

    # owner actions
    def enable(self, admin_username: str, password: str) -> dict:
        with self._lock:
            if self.enabled:
                raise TeamError("Team mode is already on.", 409)
            name = _check_username(admin_username)
            _check_password_rules(password)
            self._data["users"][name] = {"role": "admin", "hash": hash_password(password), "created": _now_iso(), "disabled": False}
            self._data["enabled"] = True
            self._data["enabled_at"] = _now_iso()
            self._save()
            return {"enabled": True, "users": self.users()}

    def disable(self) -> dict:
        with self._lock:
            self._data["enabled"] = False
            self._sessions.clear()
            self._save()
            return {"enabled": False}

    # users
    def add_user(self, username: str, password: str, role: str = "viewer") -> dict:
        with self._lock:
            name = _check_username(username)
            _check_role(role)
            _check_password_rules(password)
            if name in self._data["users"]:
                raise TeamError("That user name is taken.", 409)
            self._data["users"][name] = {"role": role, "hash": hash_password(password), "created": _now_iso(), "disabled": False}
            self._save()
            return self._public_user(name, self._data["users"][name])

    def update_user(self, username: str, role: str | None = None, disabled: bool | None = None, password: str | None = None) -> dict:
        with self._lock:
            name = (username or "").strip().lower()
            user = self._data["users"].get(name)
            if user is None:
                raise TeamError("No such user.", 404)
            losing_admin = (role is not None and role != "admin") or bool(disabled)
            if user.get("role") == "admin" and losing_admin and self._admins(exclude=name) == 0:
                raise TeamError("Keep at least one active admin.", 409)
            if role is not None:
                user["role"] = _check_role(role)
            if disabled is not None:
                user["disabled"] = bool(disabled)
            if password is not None:
                _check_password_rules(password)
                user["hash"] = hash_password(password)
            if disabled or password is not None or role is not None:
                self._end_sessions(name)
            self._save()
            return self._public_user(name, user)

    def delete_user(self, username: str) -> dict:
        with self._lock:
            name = (username or "").strip().lower()
            user = self._data["users"].get(name)
            if user is None:
                raise TeamError("No such user.", 404)
            if user.get("role") == "admin" and self._admins(exclude=name) == 0:
                raise TeamError("Keep at least one active admin.", 409)
            del self._data["users"][name]
            self._end_sessions(name)
            self._save()
            return {"deleted": name}

    # sessions
    def _key(self, token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def _end_sessions(self, name: str) -> None:
        for key in [key for key, session in self._sessions.items() if session["username"] == name]:
            del self._sessions[key]

    def _locked(self, key: str, now: float) -> float:
        recent = [moment for moment in self._failures.get(key, []) if now - moment < LOCKOUT_SECONDS]
        self._failures[key] = recent
        if len(recent) >= MAX_FAILURES:
            return LOCKOUT_SECONDS - (now - recent[-MAX_FAILURES])
        return 0.0

    def login(self, username: str, password: str, client: str = "") -> dict:
        with self._lock:
            if not self.enabled:
                raise TeamError("Team mode is off.", 409)
            name = (username or "").strip().lower()
            now = self.clock()
            keys = [f"user:{name}", f"ip:{client}"]
            wait = max(self._locked(key, now) for key in keys)
            if wait > 0:
                raise TeamError(f"Too many failed sign-ins. Try again in {int(wait) + 1} seconds.", 429)
            user = self._data["users"].get(name)
            # Hash even for unknown users so a reply's timing does not show which names exist.
            valid = check_password(password or "", user["hash"] if user else self._dummy_hash())
            if not user or not valid or user.get("disabled"):
                for key in keys:
                    self._failures.setdefault(key, []).append(now)
                raise TeamError("Wrong user name or password, or the account is disabled.", 401)
            for key in keys:
                self._failures.pop(key, None)
            token = secrets.token_urlsafe(32)
            expires = now + self.session_hours() * 3600
            self._sessions[self._key(token)] = {"username": name, "expires": expires, "client": client}
            return {"token": token, "username": name, "role": user["role"], "expires": expires, "max_age": int(expires - now)}

    def logout(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(self._key(token or ""), None)

    def session(self, token: str | None) -> dict | None:
        """The signed-in user for a session token, or None."""
        if not token or not self.enabled:
            return None
        with self._lock:
            key = self._key(token)
            session = self._sessions.get(key)
            if not session:
                return None
            if session["expires"] <= self.clock():
                del self._sessions[key]
                return None
            user = self._data["users"].get(session["username"])
            if not user or user.get("disabled"):
                del self._sessions[key]
                return None
            return {"username": session["username"], "role": user["role"]}


def bind_allowed(bind_host: str, team_enabled: bool) -> bool:
    """The app may listen beyond this computer only while team mode is on."""
    host = (bind_host or "").strip().strip("[]").lower()
    return host in LOOPBACK_CLIENTS or team_enabled


def team_enabled_on_disk(data_dir: str | os.PathLike) -> bool:
    """Read team mode from data/team.json without starting the service, for startup checks."""
    try:
        data = read_json(Path(data_dir) / TEAM_FILE) or {}
    except ValueError:
        return False
    return bool(data.get("enabled")) and bool(data.get("users"))
