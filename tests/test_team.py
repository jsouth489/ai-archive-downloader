"""Team mode: users, roles, sign-in, and the hash-chained audit log."""

import json
import os
import stat

import pytest
from fastapi.testclient import TestClient

from app.audit import AuditLog
from app.main import create_app
from app.routes import team as team_routes
from app.security import should_inject_token
from app.team import LOCKOUT_SECONDS, TeamError, TeamService, bind_allowed, check_password, hash_password, role_for, team_enabled_on_disk
from tests.conftest import AUTH, TEST_TOKEN, make_config

LOCAL = ("127.0.0.1", 50000)
REMOTE = ("10.0.0.9", 50000)
ORIGIN = {"Origin": "http://testserver"}
PASSWORD = "correct horse battery"


class Tick:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


def _app(tmp_path, clock=None, **config):
    app = create_app(make_config(tmp_path, **config))
    data = tmp_path / "data"
    app.state.team = TeamService(data, settings=app.state.state.settings, clock=clock or Tick())
    app.state.audit = AuditLog(data)
    team_routes.register(app)
    return app


def _enable(app):
    with TestClient(app, headers=AUTH, client=LOCAL) as owner:
        reply = owner.post("/api/team/enable", json={"username": "boss", "password": PASSWORD})
        assert reply.status_code == 200, reply.text
        assert owner.post("/api/team/users", json={"username": "olive", "password": PASSWORD, "role": "operator"}).status_code == 200
        assert owner.post("/api/team/users", json={"username": "vic", "password": PASSWORD, "role": "viewer"}).status_code == 200


def _signed_in(app, username):
    client = TestClient(app, client=REMOTE)
    reply = client.post("/api/team/login", json={"username": username, "password": PASSWORD})
    assert reply.status_code == 200, reply.text
    assert "archive_session" in reply.headers["set-cookie"].lower()
    assert "httponly" in reply.headers["set-cookie"].lower() and "samesite=strict" in reply.headers["set-cookie"].lower()
    return client


def test_scrypt_hash_round_trip_and_salt():
    first = hash_password(PASSWORD)
    second = hash_password(PASSWORD)
    assert first != second and first.startswith("scrypt$16384$8$1$")
    assert check_password(PASSWORD, first) and not check_password("wrong password", first)
    assert not check_password(PASSWORD, "garbage") and not check_password(PASSWORD, "md5$x$y$z$a$b")


def test_role_table():
    assert role_for("GET", "/api/items") == "viewer"
    assert role_for("GET", "/api/export") == "admin"
    assert role_for("GET", "/api/audit") == "admin"
    assert role_for("POST", "/api/queue") == "operator"
    assert role_for("POST", "/api/items/s01-001/pause") == "operator"
    assert role_for("POST", "/api/manifest/export") == "operator"
    assert role_for("POST", "/api/settings") == "admin"
    assert role_for("POST", "/api/some/new/route") == "admin"
    assert role_for("DELETE", "/api/custom/x") == "admin"
    assert role_for("POST", "/api/team/login") is None
    assert role_for("GET", "/") is None and role_for("GET", "/static/app.js") is None


def test_team_off_refuses_other_computers_unless_network_access_is_on(tmp_path):
    app = _app(tmp_path)
    with TestClient(app, headers=AUTH, client=REMOTE) as client:
        response = client.get("/api/items")
        assert response.status_code == 403 and "only answers the computer it runs on" in response.json()["detail"]


def test_team_off_changes_nothing(tmp_path):
    app = _app(tmp_path, allow_network=True)
    with TestClient(app, client=REMOTE) as bare:
        assert bare.get("/api/items").status_code == 403
    with TestClient(app, headers=AUTH, client=REMOTE) as client:
        assert client.get("/api/items").status_code == 200
        assert client.get("/api/team").json()["enabled"] is False
    assert not (tmp_path / "data" / "audit.log").exists()
    assert should_inject_token(app.state.team, "10.0.0.9")


def test_enable_needs_the_owner_on_this_computer(tmp_path):
    app = _app(tmp_path)
    with TestClient(app, headers=AUTH, client=REMOTE) as remote:
        assert remote.post("/api/team/enable", json={"username": "boss", "password": PASSWORD}).status_code == 403
    with TestClient(app, headers=AUTH, client=LOCAL) as owner:
        short = owner.post("/api/team/enable", json={"username": "boss", "password": "short"})
        assert short.status_code == 400
        assert owner.post("/api/team/enable", json={"username": "Boss", "password": PASSWORD}).status_code == 200
        assert owner.post("/api/team/enable", json={"username": "boss2", "password": PASSWORD}).status_code == 409
    path = tmp_path / "data" / "team.json"
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    stored = json.loads(path.read_text())
    assert stored["users"]["boss"]["role"] == "admin" and PASSWORD not in path.read_text()
    assert team_enabled_on_disk(tmp_path / "data")


def test_roles_are_enforced_when_team_mode_is_on(tmp_path):
    app = _app(tmp_path)
    _enable(app)
    with TestClient(app, client=REMOTE) as nobody:
        assert nobody.get("/api/items").status_code == 401
        assert nobody.get("/api/team/status").json() == {"enabled": True}
        assert nobody.get("/").status_code == 200
    with TestClient(app, headers=AUTH, client=REMOTE) as stolen:
        assert stolen.get("/api/items").status_code == 403  # the launch token only works on this computer
    viewer = _signed_in(app, "vic")
    assert viewer.get("/api/items").status_code == 200
    assert viewer.post("/api/queue", json={"item_ids": ["s01-001"]}, headers=ORIGIN).status_code == 403
    assert viewer.get("/api/export").status_code == 403
    operator = _signed_in(app, "olive")
    assert operator.post("/api/queue", json={"item_ids": ["s01-001"]}).status_code == 403  # no Origin header
    assert operator.post("/api/queue", json={"item_ids": ["s01-001"]}, headers=ORIGIN).status_code == 200
    assert operator.post("/api/settings", json={"max_concurrent": 3}, headers=ORIGIN).status_code == 403
    admin = _signed_in(app, "boss")
    assert admin.post("/api/settings", json={"max_concurrent": 3}, headers=ORIGIN).status_code == 200
    info = admin.get("/api/team").json()
    assert info["me"] == {"username": "boss", "role": "admin"} and {row["username"] for row in info["users"]} == {"boss", "olive", "vic"}
    assert all("hash" not in row for row in info["users"])
    assert viewer.get("/api/team").json()["users"] == []
    with TestClient(app, headers=AUTH, client=LOCAL) as owner:
        assert owner.get("/api/items").status_code == 200
    assert not should_inject_token(app.state.team, "10.0.0.9") and should_inject_token(app.state.team, "127.0.0.1")


def test_audit_records_changes_with_actor_and_status(tmp_path):
    app = _app(tmp_path)
    _enable(app)
    operator = _signed_in(app, "olive")
    operator.post("/api/queue", json={"item_ids": ["s01-001"]}, headers=ORIGIN)
    operator.post("/api/settings", json={"max_concurrent": 3}, headers=ORIGIN)
    entries = app.state.audit.read(limit=50)["entries"]
    actions = [(row["actor"], row["action"], str(row["status"])) for row in entries]
    assert ("olive", "POST /api/queue", "200") in actions
    assert any(row["action"] == "POST /api/settings" and str(row["status"]) == "403" for row in entries)
    assert any(row["action"] == "signed in" and row["actor"] == "olive" for row in entries)
    assert app.state.audit.read(actor="olive", action="queue")["total"] == 1
    admin = _signed_in(app, "boss")
    assert admin.get("/api/audit/verify").json()["ok"] is True
    assert operator.get("/api/audit").status_code == 403


def test_login_lockout_and_logout(tmp_path):
    clock = Tick()
    app = _app(tmp_path, clock)
    _enable(app)
    with TestClient(app, client=REMOTE) as client:
        for _ in range(5):
            assert client.post("/api/team/login", json={"username": "vic", "password": "wrong password!"}).status_code == 401
        assert client.post("/api/team/login", json={"username": "vic", "password": PASSWORD}).status_code == 429
        clock.now += LOCKOUT_SECONDS + 1
        assert client.post("/api/team/login", json={"username": "vic", "password": PASSWORD}).status_code == 200
        assert client.get("/api/items").status_code == 200
        assert client.post("/api/team/logout", headers=ORIGIN).status_code == 200
        assert client.get("/api/items").status_code == 401


def test_sessions_expire_and_end_when_a_user_is_disabled(tmp_path):
    clock = Tick()
    app = _app(tmp_path, clock)
    _enable(app)
    viewer = _signed_in(app, "vic")
    assert viewer.get("/api/items").status_code == 200
    clock.now += 13 * 3600
    assert viewer.get("/api/items").status_code == 401
    viewer = _signed_in(app, "vic")
    admin = _signed_in(app, "boss")
    assert admin.patch("/api/team/users/vic", json={"disabled": True}, headers=ORIGIN).status_code == 200
    assert viewer.get("/api/items").status_code == 401


def test_last_admin_is_kept(tmp_path):
    service = TeamService(tmp_path)
    service.enable("boss", PASSWORD)
    with pytest.raises(TeamError):
        service.delete_user("boss")
    with pytest.raises(TeamError):
        service.update_user("boss", role="viewer")
    service.add_user("second", PASSWORD, "admin")
    assert service.update_user("boss", role="viewer")["role"] == "viewer"
    with pytest.raises(TeamError):
        service.add_user("bad name!", PASSWORD)
    with pytest.raises(TeamError):
        service.add_user("someone", PASSWORD, "root")


def test_disable_turns_off_the_guard(tmp_path):
    app = _app(tmp_path)
    _enable(app)
    admin = _signed_in(app, "boss")
    assert admin.post("/api/team/disable", headers=ORIGIN).status_code == 200
    with TestClient(app, headers={"X-Archive-Token": TEST_TOKEN}, client=REMOTE) as client:
        assert client.get("/api/items").status_code == 403  # network access is off, so other computers stop here
    with TestClient(app, headers={"X-Archive-Token": TEST_TOKEN}) as client:
        assert client.get("/api/items").status_code == 200
    assert not team_enabled_on_disk(tmp_path / "data")


def test_bind_allowed():
    assert bind_allowed("127.0.0.1", False) and bind_allowed("localhost", False) and bind_allowed("::1", False)
    assert not bind_allowed("0.0.0.0", False) and bind_allowed("0.0.0.0", True)


def test_audit_chain_detects_tampering(tmp_path):
    log = AuditLog(tmp_path)
    for number in range(5):
        log.write("olive", f"POST /api/queue {number}", role="operator", status=200)
    assert log.verify_chain() == {"ok": True, "lines": 5, "message": "All 5 lines check out."}
    lines = log.path.read_text().splitlines()
    edited = json.loads(lines[2])
    edited["actor"] = "mallory"
    log.path.write_text("\n".join([*lines[:2], json.dumps(edited), *lines[3:]]) + "\n")
    result = log.verify_chain()
    assert not result["ok"] and result["broken_at"] == 3
    log.path.write_text("\n".join([*lines[:2], *lines[3:]]) + "\n")
    assert AuditLog(tmp_path).verify_chain()["broken_at"] == 3
    log.path.write_text("\n".join(lines[1:]) + "\n")
    assert AuditLog(tmp_path).verify_chain()["broken_at"] == 1


def test_audit_rotates_and_keeps_the_chain(tmp_path):
    log = AuditLog(tmp_path, max_bytes=800)
    for number in range(12):
        log.write("owner", f"POST /api/x/{number}", detail="d" * 40)
    assert log.rotated.is_file()
    assert log.verify_chain()["ok"]
    fresh = AuditLog(tmp_path, max_bytes=800)
    fresh.write("owner", "after restart")
    assert fresh.verify_chain()["ok"]
    assert fresh.read(limit=1)["entries"][0]["action"] == "after restart"


def test_audit_fields_are_clipped_to_one_line(tmp_path):
    log = AuditLog(tmp_path)
    log.write("a\nb", "x" * 2000)
    entry = log.read()["entries"][0]
    assert entry["actor"] == "a b" and len(entry["action"]) == 500
