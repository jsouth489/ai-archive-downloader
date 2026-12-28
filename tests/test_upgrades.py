from pathlib import Path

from app.categories import assign_category, suggest_category
from app.fsbrowse import browse, make_subdir
from app.installers import detect_environment, find_hf_binary, install_plan
from app.latest import check_latest
from app.main import create_app
from tests.conftest import AUTH, make_config


def test_folder_browser_lists_searches_and_creates(tmp_path):
    nested = tmp_path / "Desktop"
    nested.mkdir()
    (tmp_path / "notes.txt").write_text("not a folder", encoding="utf-8")
    listed = browse(str(tmp_path), "")
    names = [row["name"] for row in listed["dirs"]]
    assert "Desktop" in names
    assert "notes.txt" not in names
    assert listed["free_bytes"] is not None
    filtered = browse(str(tmp_path), "desk")
    assert [row["name"] for row in filtered["dirs"]] == ["Desktop"]
    created = make_subdir(str(tmp_path), "AI Models")
    assert Path(created).is_dir()
    try:
        make_subdir(str(tmp_path), "../escape")
    except ValueError:
        pass
    else:
        raise AssertionError("mkdir accepted a traversal name")


def test_categories_cover_catalog_and_suggestions(client):
    items = client.get("/api/items").json()["items"]
    assert all(item["category"] for item in items)
    assert client.get("/api/items", params={"category": "custom"}).json()["count"] == 0
    weights = client.get("/api/items", params={"category": "open_weight_model", "q": "jevos v5"}).json()["items"]
    assert weights and weights[0]["category"] == "open_weight_model"
    packs = client.get("/api/packs", params={"category": "open_weight_model"}).json()["packs"]
    assert any("Kimi" in pack["title"] for pack in packs)
    assert suggest_category({"kind": "hf", "method": "hf_snapshot", "name": "Demo", "src": "acme/demo"}) == "open_weight_model"
    assert suggest_category({"kind": "git", "method": "git", "name": "widget", "note": "library"}) == "harness_runtime"
    assert suggest_category({"download_url": "https://example.com/app.json", "kind": "http"}) == "config_files"
    sample = {"name": "FLUX.2 klein 4B VAE", "method": "hf_files", "download_url": "", "src": "org/vae"}
    assert assign_category(sample) == "encoders_vaes"


def test_install_plans_and_venv_hf(tmp_path):
    darwin = install_plan("hf", {"os": "Darwin", "managers": ["brew", "pip"]})
    if darwin.get("library_ok"):
        assert darwin["argv"] == []
        assert "huggingface_hub" in darwin["display"]
    else:
        assert "huggingface_hub[cli]" in " ".join(darwin["argv"])
        assert darwin["fallback_argv"][:2] == ["brew", "install"]
    windows = install_plan("git", {"os": "Windows", "managers": ["winget"]})
    assert "Git.Git" in windows["argv"]
    linux = install_plan("docker", {"os": "Linux", "managers": ["apt-get"]})
    assert "apt-get" in linux["argv"]
    assert linux["next_action"]
    binary = tmp_path / "bin" / "hf"
    binary.parent.mkdir()
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    assert find_hf_binary(prefix=tmp_path, executable=tmp_path / "bin" / "python") == str(binary)
    env = detect_environment()
    assert env["os"]
    assert "pip" in env["managers"]


def test_check_latest_skips_release_candidates_and_vendor_pages():
    releases = [
        {"tag_name": "v9.0.0-rc1", "prerelease": False, "draft": False, "assets": [{"name": "Git-9.0.0-rc1-64-bit.exe", "size": 1, "browser_download_url": "https://example.com/rc"}]},
        {"tag_name": "v8.0.0", "prerelease": False, "draft": False, "html_url": "https://example.com/stable", "assets": [{"name": "Git-8.0.0-64-bit.exe", "size": 42, "browser_download_url": "https://example.com/stable.exe"}]},
    ]
    found = check_latest({"name": "Git", "latest_repo": "git-for-windows/git", "latest_asset": "git-windows-x64-exe"}, fetch=lambda url: releases)
    assert found["version"] == "v8.0.0"
    assert found["size"] == 42
    vendor = check_latest({"name": "LM Studio installers (Windows, Linux, macOS)"})
    assert vendor["live"] is False
    assert "lmstudio.ai" in vendor["page_url"]


def test_relational_qwen_and_checksums_and_updates(tmp_path, clock, disk):
    import hashlib

    from fastapi.testclient import TestClient

    digest = hashlib.sha256(b"data").hexdigest()

    def fetch_checksum(url, token=None):
        return [{"type": "file", "path": "weights.safetensors", "size": 4, "lfs": {"sha256": digest}}]

    def fetch_updates(url):
        if "catalog.json" in url:
            return {"items": [{"name": "Feed Model", "src": "acme/feed-model", "method": "hf_snapshot", "kind": "hf", "suite": 1, "tier": "opt", "category": "open_weight_model", "gb": 1, "license": "Apache-2.0"}]}
        if "api/models" in url:
            return [{"id": "Qwen/brand-new-flagship"}]
        return {"tag_name": "v9", "assets": []}

    app = create_app(make_config(tmp_path, clock=clock, disk=disk, checksum_fetch=fetch_checksum, update_fetch=fetch_updates))
    with TestClient(app, headers=AUTH) as client:
        qwen = client.get("/api/items", params={"q": "Qwen4-35B-A3B (BF16"}).json()["items"]
        assert qwen[0]["maker"] == "Qwen"
        assert qwen[0]["section"] == "open_weight_models"
        related = client.get("/api/items").json()["items"]
        llama = next(item for item in related if item["name"].startswith("llama.cpp source"))
        assert "Qwen" not in (llama.get("related_makers") or [])
        assert any("qwen_3_4b" in item["name"] and "Qwen" in (item.get("related_makers") or []) for item in related)
        qwen = client.get("/api/items", params={"maker": "Qwen"}).json()["items"]
        bf16 = next(item for item in qwen if item["name"].startswith("Qwen4-35B-A3B (BF16"))
        assert all(not item["name"].startswith("llama.cpp") for item in qwen)
        folder = tmp_path / "nas" / "01-llms" / "Qwen4-35B-A3B"
        folder.mkdir(parents=True)
        (folder / "weights.safetensors").write_bytes(b"data")
        checked = client.post(f"/api/items/{bf16['id']}/checksum?compute_local=true").json()
        assert checked["files"][0]["status"] == "match"
        status = client.post("/api/updates/check").json()
        assert status["feed_count"] >= 1
        applied = client.post("/api/updates/apply", json={"items": status["feed_new"][:1]}).json()
        assert applied["added"]
        found = client.get("/api/items", params={"q": "Feed Model"}).json()["count"]
        assert found == 1


def test_install_job_and_folder_api(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk))
    from fastapi.testclient import TestClient

    with TestClient(app, headers=AUTH) as client:
        listed = client.get("/api/fs/browse", params={"path": str(tmp_path)}).json()
        assert listed["path"]
        created = client.post("/api/fs/mkdir", json={"path": str(tmp_path), "name": "archive-root"}).json()
        assert created["path"].endswith("archive-root")
        job = client.post("/api/prereqs/install", json={"tool": "hf"}).json()
        assert "huggingface_hub" in job["command"]
        for _ in range(20):
            current = client.get(f"/api/prereqs/jobs/{job['id']}").json()
            if current["status"] != "running":
                break
        assert current["status"] == "finished"
        assert current["ok"] is True
        meta = client.get("/api/meta").json()
        assert meta["unverified"] == [] or "unverified" not in meta or meta.get("unverified") in ([], None)
