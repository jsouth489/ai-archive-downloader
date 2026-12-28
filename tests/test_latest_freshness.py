"""Live version and size checks for Hugging Face, GitHub, Kiwix and direct HTTP items."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.auto_refresh import AutoRefresh
from app.catalog_updater import CatalogUpdater
from app.latest import check_latest
from app.main import ROOT, create_app
from tests.conftest import AUTH, make_config

HF_ITEM = {
    "id": "hf-demo",
    "name": "Demo weights",
    "src": "acme/demo-model",
    "kind": "hf",
    "method": "hf_files",
    "include": ["Q4_K_M.gguf", "config.json"],
    "exclude": [],
}

GITHUB_JEV = {
    "id": "s03-014",
    "name": "jevos v5 Q4_K_M weights",
    "src": "https://github.com/feder-cr/jev/releases/tag/jevos-v5",
    "kind": "web",
    "method": "http",
    "latest_repo": "feder-cr/jev",
    "download_url": "https://github.com/feder-cr/jev/releases/download/jevos-v5/jevos-v5-q4_k_m.gguf",
}

KIWIX_ITEM = {
    "id": "kiwix-wiki",
    "name": "Wikipedia ZIM",
    "src": "download.kiwix.org/zim/wikipedia",
    "kind": "web",
    "method": "http",
    "download_url": "https://download.kiwix.org/zim/wikipedia/wikipedia_en_all_nopic_2026-06.zim",
}

HTTP_ITEM = {
    "id": "direct-http",
    "name": "Direct file",
    "src": "https://example.com/files/tool.bin",
    "kind": "web",
    "method": "http",
    "download_url": "https://example.com/files/tool.bin",
}


def test_hugging_face_resolver_sums_include_patterns_and_records_sha():
    pages = {
        "https://huggingface.co/api/models/acme/demo-model?blobs=true": {
            "id": "acme/demo-model",
            "sha": "abc123def456",
            "lastModified": "2026-12-01T12:00:00.000Z",
            "siblings": [
                {"rfilename": "Q4_K_M.gguf", "size": 1000},
                {"rfilename": "config.json", "size": 50},
                {"rfilename": "fp16.safetensors", "size": 9000},
            ],
        }
    }

    found = check_latest(HF_ITEM, fetch=lambda url: pages[url])
    assert found["ok"] is True
    assert found["live"] is True
    assert found["version"] == "abc123def456"
    assert found["size"] == 1050
    assert found["updated_at"] == "2026-12-01T12:00:00.000Z"
    assert "acme/demo-model" in (found["download_url"] or found["page_url"])


def test_github_release_matches_asset_name_pattern_from_download_url():
    releases = [
        {
            "tag_name": "jevos-v6-rc1",
            "prerelease": True,
            "draft": False,
            "assets": [{"name": "jevos-v6-rc1-q4_k_m.gguf", "size": 1, "browser_download_url": "https://example.com/rc"}],
        },
        {
            "tag_name": "jevos-v6",
            "prerelease": False,
            "draft": False,
            "html_url": "https://github.com/feder-cr/jev/releases/tag/jevos-v6",
            "published_at": "2026-12-20T08:00:00Z",
            "assets": [
                {"name": "checksums.txt", "size": 12, "browser_download_url": "https://example.com/sums"},
                {"name": "jevos-v6-q8_0.gguf", "size": 99, "browser_download_url": "https://example.com/q8"},
                {"name": "jevos-v6-q4_k_m.gguf", "size": 700000000, "browser_download_url": "https://github.com/feder-cr/jev/releases/download/jevos-v6/jevos-v6-q4_k_m.gguf"},
            ],
        },
    ]
    found = check_latest(GITHUB_JEV, fetch=lambda url: releases)
    assert found["live"] is True
    assert found["version"] == "jevos-v6"
    assert found["size"] == 700000000
    assert found["download_url"].endswith("jevos-v6-q4_k_m.gguf")
    assert found["updated_at"] == "2026-12-20T08:00:00Z"
    from app.latest import asset_name_pattern

    assert asset_name_pattern("jevos-v5-q4_k_m.gguf", "jevos-v5")("jevos-v6-q4_k_m.gguf")
    assert not asset_name_pattern("jevos-v5-q4_k_m.gguf", "jevos-v5")("jevos-v6-q8_0.gguf")


def test_roo_code_asset_rule_accepts_a_newer_vsix_name():
    releases = [
        {
            "tag_name": "v3.55.0",
            "prerelease": False,
            "draft": False,
            "html_url": "https://example.com/roo",
            "assets": [{"name": "roo-cline-3.55.0.vsix", "size": 44, "browser_download_url": "https://example.com/roo.vsix"}],
        }
    ]
    found = check_latest(
        {
            "name": "Roo Code",
            "latest_repo": "RooCodeInc/Roo-Code",
            "latest_asset": "roo-vsix",
            "download_url": "https://github.com/RooCodeInc/Roo-Code/releases/download/v3.54.0/roo-cline-3.54.0.vsix",
        },
        fetch=lambda url: releases,
    )
    assert found["version"] == "v3.55.0"
    assert found["size"] == 44


def test_kiwix_directory_picks_the_newest_matching_zim():
    listing = """
    <html><body>
    <a href="wikipedia_en_all_nopic_2026-06.zim">wikipedia_en_all_nopic_2026-06.zim</a> 2026-06-01 10:00  11G
    <a href="wikipedia_en_all_nopic_2026-11.zim">wikipedia_en_all_nopic_2026-11.zim</a> 2026-11-02 10:00  12G
    <a href="wikipedia_en_all_maxi_2026-11.zim">wikipedia_en_all_maxi_2026-11.zim</a> 2026-11-02 10:00  90G
    </body></html>
    """

    def fetch(url):
        if url.rstrip("/").endswith("/zim/wikipedia"):
            return listing
        if url.endswith("wikipedia_en_all_nopic_2026-11.zim"):
            return {"size": 12884901888, "last_modified": "Sun, 02 Nov 2026 10:00:00 GMT", "url": url}
        raise AssertionError(url)

    found = check_latest(KIWIX_ITEM, fetch=fetch)
    assert found["live"] is True
    assert found["version"] == "2026-11"
    assert found["size"] == 12884901888
    assert found["download_url"].endswith("wikipedia_en_all_nopic_2026-11.zim")


def test_direct_http_head_reads_size_and_last_modified():
    def fetch(url):
        assert url == HTTP_ITEM["download_url"]
        return {"size": 4096, "last_modified": "Wed, 02 Dec 2026 00:00:00 GMT", "url": url}

    found = check_latest(HTTP_ITEM, fetch=fetch)
    assert found["live"] is True
    assert found["size"] == 4096
    assert found["download_url"] == HTTP_ITEM["download_url"]
    assert found["updated_at"]


def test_check_latest_persists_timestamps_on_the_item_record(tmp_path):
    pages = {
        "https://huggingface.co/api/models/Qwen/Qwen4-35B-A3B?blobs=true": {
            "sha": "fff111",
            "lastModified": "2026-11-11T00:00:00.000Z",
            "siblings": [{"rfilename": "model.safetensors", "size": 1234}],
        }
    }

    def latest_fetch(url):
        if url in pages:
            return pages[url]
        raise AssertionError(url)

    app = create_app(make_config(tmp_path, latest_fetch=latest_fetch))
    item = next(row for row in app.state.catalog.items.values() if row.get("src") == "Qwen/Qwen4-35B-A3B")
    with TestClient(app, headers=AUTH) as client:
        result = client.post(f"/api/items/{item['id']}/check-latest").json()
        assert result["live"] is True
        assert result["latest_checked_at"]
        listed = client.get("/api/items", params={"q": item["name"]}).json()["items"][0]
        assert listed["latest_checked_at"] == result["latest_checked_at"]
        assert listed["latest_version"] == "fff111"
        assert listed["latest_size"] == 1234
        assert listed["latest_updated_at"] == "2026-11-11T00:00:00.000Z"
        record = app.state.state.record(item["id"])
        assert record["latest_checked_at"]
        assert record["latest_download_url"]


def test_item_rows_show_last_checked_and_last_updated():
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert "Last checked" in script
    assert "Last updated" in script
    assert "latest_checked_at" in script
    assert "latest_updated_at" in script


def test_catalog_updater_matches_hugging_face_by_exact_repo_id():
    items = [
        {"name": "Brand New Flagship", "src": "Qwen/Qwen2.5-7B-Instruct", "kind": "hf"},
        {"name": "Other", "src": "https://huggingface.co/acme/kept-model", "kind": "hf"},
    ]

    def fetch(url):
        if "catalog.json" in url:
            return {"items": []}
        if "author=Qwen" in url:
            return [{"id": "Qwen/brand-new-flagship"}, {"id": "Qwen/Qwen2.5-7B-Instruct"}]
        if "api/models" in url:
            return []
        return {"tag_name": "", "assets": []}

    status = CatalogUpdater(fetch=fetch).check(items)
    sources = {row["src"] for row in status["upstream_new"]}
    assert "Qwen/brand-new-flagship" in sources
    assert "Qwen/Qwen2.5-7B-Instruct" not in sources
    from app.catalog_updater import hf_repo_id

    assert hf_repo_id({"src": "https://huggingface.co/acme/kept-model", "kind": "hf"}) == "acme/kept-model"
    assert status["checked_at"]


def test_catalog_updater_picks_github_assets_by_name_pattern_not_first_asset():
    assets = [
        {"name": "SHA256SUMS.txt", "browser_download_url": "https://example.com/sums"},
        {"name": "llama-b9999-bin-win-cuda-x64.zip", "browser_download_url": "https://example.com/win.zip"},
        {"name": "llama-b9999-bin-ubuntu-x64.zip", "browser_download_url": "https://example.com/linux.zip"},
    ]
    from app.catalog_updater import pick_release_asset

    picked = pick_release_asset(assets, repo="ggml-org/llama.cpp")
    assert picked["name"] != "SHA256SUMS.txt"
    assert picked["browser_download_url"].endswith(".zip")

    def fetch(url):
        if "catalog.json" in url:
            return {"items": []}
        if "api/models" in url:
            return []
        if "llama.cpp" in url:
            return {"tag_name": "b9999", "assets": assets}
        return {"tag_name": "v0", "assets": [{"name": "notes.txt", "browser_download_url": "https://example.com/notes"}]}

    status = CatalogUpdater(fetch=fetch).check([])
    llama = next(row for row in status["upstream_new"] if "llama.cpp" in row["name"])
    assert llama["download_url"].endswith(".zip")
    assert status["checked_at"]


def test_daily_auto_refresh_also_runs_catalog_metadata_check(tmp_path):
    calls = {"refresh": 0, "catalog": 0}

    class State:
        def settings(self):
            return {"auto_refresh_enabled": True, "auto_refresh_time": "03:00"}

    class Refresh:
        def running(self):
            return False

        def run_now(self, download=True, confirm_space=True):
            calls["refresh"] += 1
            return {"status": "done", "message": "Checked.", "compared": 1, "failed": 0}

    class Updater:
        def check(self, items):
            calls["catalog"] += 1
            return {"checked": True, "checked_at": "2026-12-28T03:00:00+00:00", "feed_new": [], "upstream_new": [], "error": ""}

        def status(self):
            return {"checked": True, "checked_at": "2026-12-28T03:00:00+00:00"}

    job = AutoRefresh(
        Refresh(),
        State(),
        tmp_path,
        catalog_check=lambda: Updater().check([]),
        catalog_status=lambda: Updater().status(),
    )
    result = job.run_once(reason="manual")
    assert calls["refresh"] == 1
    assert calls["catalog"] == 1
    status = job.status()
    assert status["last_success_at"]
    assert status["catalog_checked_at"]
    assert result["catalog"]["checked_at"]


def test_refresh_status_exposes_both_timestamps(tmp_path):
    app = create_app(make_config(tmp_path, update_fetch=lambda url: [] if "huggingface" in url or "catalog.json" in url else {"tag_name": "", "assets": []}))
    with TestClient(app, headers=AUTH) as client:
        client.post("/api/auto-refresh/run")
        payload = client.get("/api/refresh").json()
        assert "last_success_at" in payload["auto"]
        assert "catalog_checked_at" in payload["auto"]
        watch = client.get("/api/update-watch").json()
        assert "last_run_at" in watch
        updater = client.get("/api/updates/status").json()
        client.post("/api/updates/check")
        updater = client.get("/api/updates/status").json()
        assert updater["checked_at"]


def test_catalog_refresh_workflow_runs_off_the_hour_and_opens_prs():
    text = (ROOT / ".github" / "workflows" / "catalog-refresh.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch" in text
    assert 'cron: "0 14 * * 1"' not in text
    assert "cron:" in text
    assert "pip install" in text
    assert "cryptography" in text
    assert "gh pr create" in text
    assert "gh pr list" in text
    assert "git push origin main" not in text
    json.loads("{}")
    Path(".")
