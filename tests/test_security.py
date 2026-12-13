"""Phase 1 hardening: the local API only answers its own page."""

import pytest
from fastapi.testclient import TestClient

from app.downloaders import DownloadSpec, curl_argv, git_argv, hf_argv, safe_arg
from app.main import create_app
from app.security import LocalGuard, host_name, inject_token
from tests.conftest import AUTH, TEST_TOKEN, make_config


def test_rebinding_host_is_refused(client):
    response = client.get("/api/snapshot", headers={"Host": "attacker.example:8765"})
    assert response.status_code == 403
    response = client.post(
        "/api/settings",
        json={"post_queue_command_enabled": True},
        headers={"Host": "attacker.example:8765", "Origin": "http://attacker.example:8765"},
    )
    assert response.status_code == 403


def test_loopback_hosts_are_allowed(client):
    for host in ("127.0.0.1:8765", "localhost:8765", "[::1]:8765"):
        assert client.get("/api/health", headers={"Host": host}).status_code == 200


def test_foreign_origin_is_refused(client):
    response = client.post("/api/queue/pause-all", headers={"Origin": "https://evil.example"})
    assert response.status_code == 403


def test_token_is_required_on_the_api(app):
    with TestClient(app) as bare:
        assert bare.get("/api/health").status_code == 200
        assert bare.get("/api/snapshot").status_code == 403
        assert bare.get("/api/fs/browse", params={"path": "/"}).status_code == 403
        assert bare.get("/api/snapshot", headers={"X-Archive-Token": "wrong"}).status_code == 403
        assert bare.get("/api/snapshot", headers=AUTH).status_code == 200


def test_index_carries_the_token(app):
    with TestClient(app) as bare:
        page = bare.get("/")
        assert page.status_code == 200
        assert f'<meta name="archive-token" content="{TEST_TOKEN}">' in page.text
        assert page.headers["cache-control"] == "no-store"


def test_random_token_per_launch(tmp_path, monkeypatch):
    monkeypatch.delenv("AI_ARCHIVE_TOKEN", raising=False)
    first = create_app(make_config(tmp_path, api_token=None))
    second = create_app(make_config(tmp_path, api_token=None))
    assert first.state.api_token != second.state.api_token
    assert len(first.state.api_token) >= 32


def test_guard_helpers():
    assert host_name("[::1]:8765") == "::1"
    assert host_name("LocalHost:8765") == "localhost"
    assert host_name("127.0.0.1") == "127.0.0.1"
    guard = LocalGuard(None, frozenset({"127.0.0.1"}), "t")
    assert guard.check("GET", "/", {"host": "127.0.0.1:1"}) is None
    assert guard.check("GET", "/api/x", {"host": "127.0.0.1:1"}) is not None
    assert guard.check("POST", "/api/x", {"host": "127.0.0.1:1", "x-archive-token": "t", "origin": "null"}) is not None
    assert "archive-token" in inject_token("<head>\n<title>x</title>", "abc")


def test_custom_command_needs_local_opt_in(client, app):
    locked = client.post("/api/settings", json={"post_queue_command": "calc.exe"})
    assert locked.status_code == 403
    locked = client.post("/api/settings", json={"post_queue_command_enabled": True})
    assert locked.status_code == 403
    unchanged = client.post("/api/settings", json={"post_queue_command": "", "post_queue_command_enabled": False})
    assert unchanged.status_code == 200
    assert client.get("/api/meta").json()["post_queue_command_allowed"] is False
    imported = client.post("/api/import", json={"settings": {"post_queue_command": "calc.exe", "post_queue_command_enabled": True}})
    assert imported.status_code == 403
    app.state.config.user_config_path.write_text('{"allow_post_queue_command": true}', encoding="utf-8")
    assert client.post("/api/settings", json={"post_queue_command": "echo done", "post_queue_command_enabled": True}).status_code == 200
    assert client.get("/api/meta").json()["post_queue_command_allowed"] is True


def test_command_switched_off_at_start_without_opt_in(tmp_path):
    app = create_app(make_config(tmp_path, settings={"post_queue_command": "echo hi", "post_queue_command_enabled": True}))
    assert app.state.state.settings()["post_queue_command_enabled"] is False


def test_base_dir_save_keeps_other_user_config(client, app, tmp_path):
    app.state.config.user_config_path.write_text('{"allow_post_queue_command": true}', encoding="utf-8")
    target = tmp_path / "elsewhere"
    target.mkdir()
    assert client.post("/api/base-dir", json={"path": str(target)}).status_code == 200
    stored = app.state.config.user_config_path.read_text(encoding="utf-8")
    assert "allow_post_queue_command" in stored and "elsewhere" in stored


def _custom(**overrides):
    item = {
        "id": "custom-x",
        "custom": True,
        "name": "X",
        "method": "hf_snapshot",
        "src": "org/model",
        "tier": "opt",
        "category": "custom",
        "relpath": "01-llms/custom/x",
        "include": [],
    }
    item.update(overrides)
    return item


@pytest.mark.parametrize(
    "bad",
    [
        {"method": "docker", "src": "evil/image"},
        {"method": "pip", "src": "evil"},
        {"src": "--upload-pack=calc"},
        {"method": "git", "src": "-uhttps://x"},
        {"relpath": "../../Windows"},
        {"relpath": "C:/Windows"},
        {"include": ["--token=x"]},
    ],
)
def test_import_rejects_unsafe_custom_items(client, app, bad):
    response = client.post("/api/import", json={"custom_items": {"items": [_custom(**bad)], "packs": []}})
    assert response.status_code == 200
    assert response.json()["rejected_count"] == 1
    assert not any(item["id"] == "custom-x" for item in app.state.custom.items())


def test_import_keeps_good_custom_items(client, app):
    response = client.post("/api/import", json={"custom_items": {"items": [_custom()], "packs": []}})
    assert response.json()["rejected_count"] == 0
    assert any(item["id"] == "custom-x" for item in app.state.custom.items())


def test_new_custom_item_refuses_option_like_src(client):
    response = client.post(
        "/api/custom",
        json={"name": "Bad", "suite": 1, "method": "git", "src": "--upload-pack=touch /tmp/x", "category": "custom"},
    )
    assert response.status_code == 400


def _spec(**kwargs):
    return DownloadSpec(item_id="x", is_file=False, label="x", **kwargs)


def test_argv_builders_refuse_options(tmp_path):
    with pytest.raises(ValueError):
        safe_arg("-x", "repo id")
    with pytest.raises(ValueError):
        hf_argv(_spec(method="hf_snapshot", dest=str(tmp_path), repo_id="--help"))
    with pytest.raises(ValueError):
        git_argv(_spec(method="git", dest=str(tmp_path / "new"), git_url="--upload-pack=x"))
    argv = git_argv(_spec(method="git", dest=str(tmp_path / "new"), git_url="https://github.com/a/b.git"))
    assert argv[:3] == ["git", "clone", "--"]
    curl = curl_argv(_spec(method="http", dest=str(tmp_path / "f"), url="https://x.test/f.bin"), 0)
    assert curl[-2:] == ["--", "https://x.test/f.bin"]


def test_open_path_never_runs_a_file(tmp_path, monkeypatch):
    import app.api as api_module

    started = []
    monkeypatch.setattr(api_module.subprocess, "Popen", lambda argv: started.append(argv))
    target = tmp_path / "run_me.bat"
    target.write_text("echo hi", encoding="utf-8")
    ok, shown = api_module._open_path(str(target))
    assert ok
    argv = started[0]
    # It either shows the folder, or selects the file in the file manager. It never opens the file.
    assert argv[-1] == str(tmp_path) or argv[:2] == ["open", "-R"] or argv[1].startswith("/select,")
    assert shown == str(tmp_path)
