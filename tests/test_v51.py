"""Version 5.1: upstream change alerts, agent queueing, and their guards."""

import json
import os

import pytest
from fastapi.testclient import TestClient

from app.agent_access import AGENT_TOKEN_FILE, local_url
from app.drift_watch import FIRST_RUN_DELAY
from app.main import create_app
from app.mcp_server import AgentQueueClient, ArchiveReader, handle
from app.notifications import NotificationCenter, _copy
from tests.conftest import AUTH, CATALOG, make_config

PIN = "a" * 40
UPSTREAM = "b" * 40
NEWER = "c" * 40


class Upstream:
    def __init__(self, sha):
        self.sha = sha
        self.calls = 0

    def __call__(self, url, token=None):
        self.calls += 1
        if "commits" in url or "/api/models/" in url or "hub.docker.com" in url:
            return {"sha": self.sha, "oid": self.sha, "digest": "sha256:" + self.sha}
        return []


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def _notifications():
    center = NotificationCenter(runner=lambda argv: 1, poster=lambda url, payload: 200)
    sent = []
    original = center.dispatch

    def dispatch(settings, event, detail=None, run_hook=None):
        sent.append((event, detail, run_hook))
        return original(settings, event, detail, run_hook)

    center.dispatch = dispatch
    return center, sent


def _pinned_app(tmp_path, fetch):
    app = create_app(make_config(tmp_path, checksum_fetch=fetch))
    item = next(row for row in app.state.catalog.items.values() if row["src"] == "Qwen/Qwen4-35B-A3B")
    app.state.state.update_record(item["id"], pinned_revision=PIN)
    return app, item


def test_drift_watch_alerts_once_per_upstream_change(tmp_path):
    fetch = Upstream(UPSTREAM)
    app, item = _pinned_app(tmp_path, fetch)
    watch = app.state.drift
    center, sent = _notifications()
    watch.notifications = center
    first = watch.run_once()
    assert first["alerted"] == [item["id"]] and first["checked"] == 1 and first["changed"] == [item["id"]]
    assert sent[0][0] == "upstream_changed" and sent[0][2] is False
    assert sent[0][1]["names"] == [item["name"]]
    assert app.state.state.record(item["id"])["drift"] is True
    # The same upstream revision does not alert again.
    assert watch.run_once()["alerted"] == [] and len(sent) == 1
    # A newer upstream revision alerts again.
    fetch.sha = NEWER
    assert watch.run_once()["alerted"] == [item["id"]] and len(sent) == 2
    stored = json.loads((tmp_path / "data" / "drift_watch.json").read_text())
    assert stored["checked"] == 1 and stored["changed"] == [item["id"]]


def test_drift_watch_schedule_and_off_switch(tmp_path):
    fetch = Upstream(PIN)
    app, item = _pinned_app(tmp_path, fetch)
    watch = app.state.drift
    clock = Clock()
    watch.clock = clock
    watch._started_at = clock.now
    assert not watch.due()
    clock.now += FIRST_RUN_DELAY
    assert watch.due()
    result = watch.run_once()
    assert result["alerted"] == [] and result["changed"] == [] and result["enabled"]
    assert not watch.due()
    clock.now += 24 * 3600
    assert watch.due()
    app.state.state.update_settings({"drift_check_hours": 0})
    assert not watch.due() and watch.status()["enabled"] is False and watch.status()["next_run_at"] == ""


def test_drift_watch_records_errors_without_raising(tmp_path):
    def broken(url, token=None):
        raise RuntimeError("network down")

    app, item = _pinned_app(tmp_path, broken)
    result = app.state.drift.run_once()
    assert result["alerted"] == []
    row = app.state.drift.check()["items"][0]
    assert row["drift"] is False


def test_drift_watch_endpoints_and_setting_validation(tmp_path):
    fetch = Upstream(UPSTREAM)
    app, item = _pinned_app(tmp_path, fetch)
    app.state.drift.notifications = _notifications()[0]
    with TestClient(app, headers=AUTH) as client:
        status = client.get("/api/drift-watch").json()
        assert status["enabled"] and status["interval_hours"] == 24 and status["last_run_at"] == ""
        ran = client.post("/api/drift-watch/run").json()
        assert ran["alerted"] == [item["id"]] and ran["last_run_at"]
        assert client.post("/api/settings", json={"drift_check_hours": 200}).status_code == 400
        assert client.post("/api/settings", json={"drift_check_hours": 0}).json()["settings"]["drift_check_hours"] == 0
        # The manual check still works and returns the same shape as before.
        manual = client.post("/api/revisions/check-drift", json={"item_ids": [item["id"]]}).json()
        assert manual["drifted"] == 1 and "unreadable" not in manual["items"][0]


def test_upstream_changed_copy():
    assert "Upstream changed for Qwen" in _copy("upstream_changed", {"names": ["Qwen"], "count": 1})[1]
    many = _copy("upstream_changed", {"names": ["a", "b", "c", "d", "e"], "count": 5})[1]
    assert "5 items: a, b, c and 2 more" in many


def test_agent_queueing_is_off_by_default(tmp_path):
    app = create_app(make_config(tmp_path))
    with TestClient(app, headers=AUTH) as client:
        assert not (tmp_path / "data" / AGENT_TOKEN_FILE).exists()
        refused = client.post("/api/agent/queue", json={"item_ids": ["s01-001"]})
        assert refused.status_code == 403 and "off" in refused.json()["detail"]


def test_agent_token_opens_only_the_queue_endpoint(tmp_path):
    app = create_app(make_config(tmp_path))
    token_file = tmp_path / "data" / AGENT_TOKEN_FILE
    with TestClient(app, headers=AUTH) as client:
        assert client.post("/api/settings", json={"agent_queue_enabled": True}).status_code == 200
        access = json.loads(token_file.read_text())
        assert access["url"] == "http://127.0.0.1:8765" and access["token"] != AUTH["X-Archive-Token"]
        if os.name == "posix":
            assert oct(token_file.stat().st_mode & 0o777) == "0o600"
        agent = {"X-Archive-Token": access["token"]}
        queued = client.post("/api/agent/queue", json={"item_ids": ["s01-001"]}, headers=agent)
        assert queued.status_code == 200 and queued.json()["queued"] == ["s01-001"]
        assert any("AI agent" in line for line in app.state.queue.logs("s01-001"))
        # The agent token opens nothing else.
        assert client.get("/api/export", headers=agent).status_code == 403
        assert client.post("/api/settings", json={"agent_queue_enabled": False}, headers=agent).status_code == 403
        assert client.post("/api/agent/queue", json={"item_ids": ["s01-001"]}, headers={"X-Archive-Token": "wrong"}).status_code == 403
        assert client.post("/api/agent/queue", json={"item_ids": ["nope"]}, headers=agent).status_code == 400
        assert client.post("/api/agent/queue", json={"item_ids": [f"x{i}" for i in range(21)]}, headers=agent).status_code == 422
        # Turning it off deletes the file and the token stops working.
        client.post("/api/settings", json={"agent_queue_enabled": False})
        assert not token_file.exists()
        assert client.post("/api/agent/queue", json={"item_ids": ["s01-002"]}, headers=agent).status_code == 403
        # Turning it back on makes a fresh token.
        client.post("/api/settings", json={"agent_queue_enabled": True})
        assert json.loads(token_file.read_text())["token"] != access["token"]
    assert not token_file.exists(), "quitting the app removes the agent token"


def test_import_cannot_turn_on_agent_access(tmp_path):
    app = create_app(make_config(tmp_path))
    with TestClient(app, headers=AUTH) as client:
        exported = client.get("/api/export").json()
        exported["settings"]["agent_queue_enabled"] = True
        assert client.post("/api/import", json=exported).status_code == 200
        assert app.state.state.settings()["agent_queue_enabled"] is False
        assert not (tmp_path / "data" / AGENT_TOKEN_FILE).exists()


def test_agent_space_check_returns_409(tmp_path, disk):
    disk.free = 0
    app = create_app(make_config(tmp_path, disk=disk, settings={"agent_queue_enabled": True}))
    with TestClient(app, headers=AUTH) as client:
        token = json.loads((tmp_path / "data" / AGENT_TOKEN_FILE).read_text())["token"]
        short = client.post("/api/agent/queue", json={"item_ids": ["s01-001"]}, headers={"X-Archive-Token": token})
        assert short.status_code == 409 and "preflight" in short.json()["detail"]


def test_local_url():
    assert local_url("0.0.0.0", 9000) == "http://127.0.0.1:9000"
    assert local_url("::1", 8765) == "http://[::1]:8765"


def _reader(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    return ArchiveReader(str(archive), CATALOG, tmp_path / "data")


def _call(reader, client, arguments):
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "queue_items", "arguments": arguments}}
    return handle(reader, message, client)["result"]


def test_mcp_queue_tool_needs_the_setting(tmp_path):
    (tmp_path / "data").mkdir()
    reader = _reader(tmp_path)
    result = _call(reader, AgentQueueClient(tmp_path / "data", poster=pytest.fail), {"item_ids": ["s01-001"]})
    assert result["isError"] and "Settings" in result["structuredContent"]["error"]


def test_mcp_queue_tool_posts_to_loopback_only(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    calls = []

    def poster(url, token, payload):
        calls.append((url, token, payload))
        return 200, {"queued": payload["item_ids"], "skipped": [], "warnings": [], "preflight": {}}

    (data / AGENT_TOKEN_FILE).write_text(json.dumps({"url": "http://127.0.0.1:8765", "token": "agent-tok"}))
    reader = _reader(tmp_path)
    done = _call(reader, AgentQueueClient(data, poster), {"item_ids": ["s01-001", "s01-002"]})
    assert not done["isError"] and done["structuredContent"]["queued"] == ["s01-001", "s01-002"]
    assert calls == [("http://127.0.0.1:8765/api/agent/queue", "agent-tok", {"item_ids": ["s01-001", "s01-002"], "confirm_space": False})]
    (data / AGENT_TOKEN_FILE).write_text(json.dumps({"url": "http://evil.example:8765", "token": "agent-tok"}))
    refused = _call(reader, AgentQueueClient(data, poster), {"item_ids": ["s01-001"]})
    assert refused["isError"] and "not on this computer" in refused["structuredContent"]["error"] and len(calls) == 1


def test_mcp_queue_tool_reports_space_and_refusals(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / AGENT_TOKEN_FILE).write_text(json.dumps({"url": "http://localhost:8765", "token": "t"}))
    reader = _reader(tmp_path)
    space = _call(reader, AgentQueueClient(data, lambda *a: (409, {"detail": {"message": "Needs 40 GB", "preflight": {"ok": False}}})), {"item_ids": ["s01-001"]})
    assert space["structuredContent"]["needs_space_confirmation"] is True
    off = _call(reader, AgentQueueClient(data, lambda *a: (403, {"detail": "Agent queueing is off."})), {"item_ids": ["s01-001"]})
    assert off["isError"]
    empty = _call(reader, AgentQueueClient(data, pytest.fail), {"item_ids": []})
    assert empty["isError"]


def test_mcp_queue_tool_against_the_real_app(tmp_path):
    app = create_app(make_config(tmp_path, settings={"agent_queue_enabled": True}))
    with TestClient(app) as client:

        def poster(url, token, payload):
            response = client.post(url.replace("http://127.0.0.1:8765", ""), json=payload, headers={"X-Archive-Token": token})
            return response.status_code, response.json()

        result = _call(_reader(tmp_path), AgentQueueClient(tmp_path / "data", poster), {"item_ids": ["s01-001"]})
        assert result["structuredContent"]["queued"] == ["s01-001"]
        assert app.state.state.record("s01-001")["status"] == "queued"
