import json

from fastapi.testclient import TestClient

from app.custom_items import CustomStore
from app.main import create_app
from app.metadata import parse_repo_input
from tests.conftest import AUTH, make_config
from tests.hub import FILE_BYTES, Hub

SECRET = "super-secret-token-xyz"


def test_parse_repo_inputs():
    assert parse_repo_input("org/new-model").src == "org/new-model"
    hf = parse_repo_input("https://huggingface.co/org/new-model/tree/main")
    assert hf.kind == "hf" and hf.src == "org/new-model" and hf.preferred_file is None
    picked = parse_repo_input("https://huggingface.co/org/new-model/resolve/main/foo/bar.gguf?download=true")
    assert picked.preferred_file == "foo/bar.gguf"
    git = parse_repo_input("https://github.com/owner/repo.git")
    assert git.kind == "git" and git.src == "owner/repo"
    asset = parse_repo_input("https://github.com/owner/repo/releases/download/v1.2.3/file.zip")
    assert asset.kind == "http" and asset.download_url.endswith("file.zip")
    direct = parse_repo_input("https://example.com/models/file.bin")
    assert direct.kind == "http"
    for bad in ["", "javascript:alert(1)", "file:///tmp/x", "not a repo", "org/name/extra"]:
        try:
            parse_repo_input(bad)
        except Exception as exc:
            assert exc.message
        else:
            raise AssertionError(bad)


def test_snapshot_started_item_and_settings(client):
    snap = client.get("/api/snapshot").json()
    assert snap["totals"]["builtin_items"] == 240
    assert client.get("/api/items", params={"status": "started"}).json()["items"] == []
    items = client.get("/api/items", params={"status": "not_started", "q": "Qwen4-35B-A3B"}).json()["items"]
    assert any(item["src"] == "Qwen/Qwen4-35B-A3B" and item["status"] == "not_started" for item in items)
    saved = client.post("/api/settings", json={"max_concurrent": 3, "throttle_enabled": True, "throttle_mbps": 12}).json()
    assert saved["settings"]["max_concurrent"] == 3
    assert saved["settings"]["throttle_enabled"] is True
    bad = client.post("/api/settings", json={"max_concurrent": 50})
    assert bad.status_code == 400


def test_manual_hash_presets_export_and_token_is_not_stored(client, app, tmp_path):
    manual = client.get("/api/manual").json()["items"]
    studio = next(item for item in manual if item["name"].startswith("LM Studio"))
    assert client.post(f"/api/manual/{studio['id']}", json={"checked": True}).json()["checked"] is True
    folder = tmp_path / "nas" / "01-llms"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "note.txt").write_text("hello\n", encoding="utf-8")
    generated = client.post("/api/hash/generate", json={"path": "01-llms"})
    assert generated.status_code == 200
    assert generated.json()["count"] == 1
    verified = client.post("/api/hash/verify", json={"path": "01-llms"}).json()
    assert verified["ok"] is True
    (folder / "note.txt").write_text("changed\n", encoding="utf-8")
    again = client.post("/api/hash/verify", json={"path": "01-llms"}).json()
    assert again["changed"] == ["note.txt"]
    outside = client.post("/api/hash/generate", json={"path": "../outside"})
    assert outside.status_code == 400
    client.post("/api/presets", json={"name": "laptop", "item_ids": [studio["id"]]})
    token = client.post("/api/auth/token", json={"token": SECRET})
    assert token.json()["token_set"] is True
    exported = client.get("/api/export").json()
    blob = json.dumps(exported)
    assert SECRET not in blob
    state_text = (tmp_path / "nas" / "_archive_state.json").read_text(encoding="utf-8")
    assert SECRET not in state_text
    assert studio["id"] in state_text
    client.post("/api/import", json={"manual_checks": {}, "presets": [{"name": "laptop", "item_ids": []}]})
    assert client.get("/api/export").json()["manual_checks"] == {}


def test_add_repo_inspect_save_queue_edit_delete(tmp_path, clock, disk):
    hub = Hub()
    try:
        app = create_app(
            make_config(
                tmp_path,
                clock=clock,
                disk=disk,
                hf_api_base=hub.origin,
                github_api_base=hub.origin,
                fake_polls=2,
            )
        )
        with TestClient(app, headers=AUTH) as client:
            missing = client.post("/api/custom/inspect", json={"query": "missing/nope"})
            assert missing.status_code == 400
            client.post("/api/auth/token", json={"token": SECRET})
            inspected = client.post("/api/custom/inspect", json={"query": "acme/demo-gguf"}).json()
            assert inspected["name"] == "Demo GGUF"
            assert inspected["license"] == "apache-2.0"
            assert inspected["gated"] is True
            assert inspected["gb"] == 5
            paths = [row["path"] for row in inspected["files"]]
            assert "model-Q4_K_M.gguf" in paths
            assert any(header == f"Bearer {SECRET}" for header in hub.seen_auth)
            saved = client.post(
                "/api/custom",
                json={
                    "name": inspected["name"],
                    "suite": 1,
                    "tier": "opt",
                    "method": "hf_files",
                    "src": inspected["src"],
                    "license": inspected["license"],
                    "gated": True,
                    "include": ["model-Q4_K_M.gguf"],
                    "files": inspected["files"],
                    "snapshot_bytes": inspected["snapshot_bytes"],
                    "new_pack_title": "Nightly experiments",
                    "queue": True,
                    "confirm_space": True,
                },
            )
            assert saved.status_code == 200, saved.text
            item = saved.json()["item"]
            assert item["gb"] == 4
            assert item["pack_id"].startswith("cp-")
            assert saved.json()["queued"]["queued"] == [item["id"]]
            assert SECRET not in (tmp_path / "data" / "custom_items.json").read_text(encoding="utf-8")
            assert (tmp_path / "nas" / "custom_items.json").exists()
            edited = client.put(
                f"/api/custom/{item['id']}",
                json={
                    "name": "Demo GGUF Q4 edited",
                    "suite": 1,
                    "tier": "opt",
                    "method": "hf_files",
                    "src": "acme/demo-gguf",
                    "license": "apache-2.0",
                    "include": ["model-Q4_K_M.gguf"],
                    "files": inspected["files"],
                    "gated": True,
                },
            )
            assert edited.status_code == 200
            assert edited.json()["item"]["name"] == "Demo GGUF Q4 edited"
            listed = client.get("/api/items", params={"q": "Demo GGUF Q4 edited"}).json()["items"]
            assert len(listed) == 1
            git = client.post("/api/custom/inspect", json={"query": "https://github.com/acme/tool"}).json()
            assert git["kind"] == "git" and git["license"] == "MIT"
            direct = client.post("/api/custom/inspect", json={"query": hub.origin + "/files/demo.bin"}).json()
            assert direct["method"] == "http"
            assert direct["snapshot_bytes"] == len(FILE_BYTES)
            duplicate = client.post(
                "/api/custom",
                json={
                    "name": "Qwen again",
                    "suite": 1,
                    "tier": "opt",
                    "method": "hf_snapshot",
                    "src": "Qwen/Qwen4-35B-A3B",
                    "license": "Apache 2.0",
                },
            )
            assert duplicate.status_code == 409
            deleted = client.delete(f"/api/custom/{item['id']}")
            assert deleted.status_code == 200
            assert client.get("/api/items", params={"q": "Demo GGUF Q4 edited"}).json()["count"] == 0
            local = tmp_path / "data" / "custom_items.json"
            remote = tmp_path / "nas" / "custom_items.json"
            local.unlink()
            reloaded = CustomStore(local, str(tmp_path / "nas"))
            assert reloaded.items() == [] or all(row["id"] != item["id"] for row in reloaded.items())
            assert remote.exists()
    finally:
        hub.close()
