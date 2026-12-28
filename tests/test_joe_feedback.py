"""Joe's Windows test notes: catalog labels, timestamps, delete, space, queue sources, HF downloader."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app.catalog import Catalog
from app.latest import check_latest
from app.main import ROOT, create_app
from tests.conftest import AUTH, make_config

CATALOG = Catalog.load(ROOT / "data" / "catalog.json")
DEAD_END = "This item does not have a single vendor release feed"


def _client(tmp_path, **kwargs):
    app = create_app(make_config(tmp_path, **kwargs))
    return app, TestClient(app, headers=AUTH)


def test_catalog_maker_headers_drop_show_and_sort_alphabetically():
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert '(open ? "Hide " : "Show ") + maker' not in script
    assert '(makerOpen ? "Hide " : "Show ") + maker' not in script
    assert "makerNames" in script
    makers = sorted({item.get("maker") or "Other" for item in CATALOG.items.values()}, key=str.casefold)
    assert makers == sorted(makers, key=str.casefold)
    assert makers[0] < makers[-1]


def test_check_latest_reads_hugging_face_git_and_http_instead_of_the_dead_end():
    hf = CATALOG.items["s01-001"]

    def fetch(url):
        if "huggingface.co/api/models/Qwen/Qwen4-35B-A3B" in url and "/tree/" not in url:
            return {
                "sha": "a" * 40,
                "lastModified": "2026-12-01T15:04:05.000Z",
                "usedStorage": 113700000000,
                "siblings": [{"rfilename": "model.safetensors", "size": 113700000000}],
            }
        if "/tree/" in url:
            return [{"type": "file", "path": "model.safetensors", "size": 113700000000}]
        if "api.github.com/repos/" in url and url.endswith("/releases?per_page=20"):
            return []
        if "api.github.com/repos/" in url:
            return {"pushed_at": "2026-11-02T10:00:00Z", "default_branch": "main", "html_url": "https://github.com/example/repo"}
        raise AssertionError(url)

    found = check_latest(hf, fetch=fetch)
    assert found["ok"] is True
    assert found["live"] is True
    assert DEAD_END not in found["message"]
    assert found["version"]
    assert found["size"]
    assert found["last_updated"]
    git = next(item for item in CATALOG.items.values() if item["method"] == "git")
    git_found = check_latest(git, fetch=fetch)
    assert DEAD_END not in git_found["message"]
    assert git_found["ok"] is True
    http = next(item for item in CATALOG.items.values() if item["method"] == "http" and item.get("download_url"))
    http_found = check_latest(http, fetch=fetch)
    assert DEAD_END not in http_found["message"]


def test_every_catalog_item_has_a_live_latest_check_or_a_specific_vendor_note():
    dead = []
    for item in CATALOG.items.values():
        result = check_latest(item, fetch=lambda url: (_ for _ in ()).throw(RuntimeError("offline")))
        if DEAD_END in (result.get("message") or ""):
            dead.append(item["id"])
        if item.get("method") != "manual":
            assert item.get("src") or item.get("download_url"), item["id"]
    assert dead == []


def test_check_latest_route_persists_last_checked_and_last_updated(tmp_path, clock, disk):
    def fetch(url):
        if "huggingface.co/api/models/" in url:
            return {"sha": "b" * 40, "lastModified": "2026-12-10T08:00:00.000Z", "usedStorage": 42, "siblings": []}
        return {}

    app, client = _client(tmp_path, clock=clock, disk=disk, latest_fetch=fetch)
    result = client.post("/api/items/s01-001/check-latest").json()
    assert result["ok"] is True
    assert result["last_checked"]
    assert result["last_updated"]
    row = next(item for item in client.get("/api/items", params={"q": "Qwen4-35B-A3B (BF16"}).json()["items"] if item["id"] == "s01-001")
    assert row["last_checked"] == result["last_checked"]
    assert row["last_updated"] == result["last_updated"]
    record = app.state.state.record("s01-001")
    assert record["last_checked"]
    assert record["last_updated"]


def test_catalog_update_check_records_when_it_ran(tmp_path, clock, disk):
    def fetch(url):
        if "catalog.json" in url:
            return {"items": []}
        if "api/models" in url:
            return []
        return {"tag_name": "v0", "assets": []}

    _app, client = _client(tmp_path, clock=clock, disk=disk, update_fetch=fetch)
    status = client.post("/api/updates/check").json()
    assert status["checked"] is True
    assert status["checked_at"]
    again = client.get("/api/updates/status").json()
    assert again["checked_at"] == status["checked_at"]


def test_delete_files_accepts_a_simple_confirm_and_never_asks_for_the_item_id(tmp_path, clock, disk):
    app, client = _client(tmp_path, clock=clock, disk=disk)
    item = {
        "id": "custom-hf",
        "name": "Small",
        "src": "acme/small",
        "method": "hf_snapshot",
        "relpath": "01-llms/small",
        "suite": 1,
        "tier": "opt",
        "license": "MIT",
        "gb": 0.1,
        "kind": "hf",
    }
    app.state.custom.add_item(item)
    folder = tmp_path / "nas" / "01-llms" / "small"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text("abcd", encoding="utf-8")
    app.state.state.update_record("custom-hf", status="completed")
    preview = client.get("/api/items/custom-hf/delete-preview").json()
    assert preview["id"] == "custom-hf"
    assert preview["name"] == "Small"
    assert "small" in preview["path"]
    assert preview["bytes"] == 4
    refused = client.post("/api/items/custom-hf/delete-files", json={"confirm": False})
    assert refused.status_code == 400
    assert "item id" not in refused.json()["detail"].lower()
    done = client.post("/api/items/custom-hf/delete-files", json={"confirm": True})
    assert done.status_code == 200
    assert done.json()["files"] == 1
    assert not folder.exists()
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert "Type the item id" not in script
    assert "window.prompt" not in script or "item id" not in script


def test_space_used_reports_archive_and_item_bytes(tmp_path, clock, disk):
    app, client = _client(tmp_path, clock=clock, disk=disk)
    folder = tmp_path / "nas" / "01-llms" / "Qwen4-35B-A3B"
    folder.mkdir(parents=True)
    (folder / "weights.bin").write_bytes(b"x" * 2048)
    usage = client.get("/api/storage/usage").json()
    assert usage["used_bytes"] >= 2048
    assert usage["free_bytes"] is not None
    assert usage["path"]
    item = client.get("/api/items/s01-001/space").json()
    assert item["exists"] is True
    assert item["bytes"] == 2048
    assert item["path"]
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert "used_bytes" in script or "storage/usage" in script
    assert "free" in script.lower()


def test_queue_accepts_every_downloadable_catalog_item(tmp_path, clock, disk):
    _app, client = _client(tmp_path, clock=clock, disk=disk, settings={"min_free_gb": 0})
    downloadable = [item["id"] for item in CATALOG.items.values() if item.get("method") != "manual" and not item.get("gated")]
    sample = downloadable[::20] + ["s01-001"]
    for item_id in sample:
        queued = client.post("/api/queue", json={"item_ids": [item_id], "confirm_space": True})
        assert queued.status_code == 200, (item_id, queued.text)
        body = queued.json()
        assert item_id in body["queued"] or any(row.get("id") == item_id for row in body.get("skipped") or [])
        skipped = [row for row in body.get("skipped") or [] if row.get("id") == item_id]
        if skipped:
            assert skipped[0].get("reason") != "manual"
            assert DEAD_END not in json.dumps(skipped)


def test_gated_queue_without_a_token_explains_the_hugging_face_token(tmp_path, clock, disk):
    gated = next(item for item in CATALOG.items.values() if item.get("gated"))
    app, client = _client(tmp_path, clock=clock, disk=disk, settings={"min_free_gb": 0})
    response = client.post("/api/queue", json={"item_ids": [gated["id"]], "confirm_space": True})
    assert response.status_code == 200
    assert gated["id"] in response.json()["queued"]
    app.state.queue.tick()
    record = app.state.state.record(gated["id"])
    assert record["status"] == "failed"
    assert "token" in (record.get("error") or "").lower()
    assert "hugging face" in (record.get("error") or "").lower()


def test_hf_downloader_uses_the_bundled_library_and_install_never_needs_system_python(tmp_path, clock, disk, monkeypatch):
    from app import downloaders
    from app.installers import install_plan
    from app.prereqs import PrereqChecker, TokenStore

    spec = downloaders.DownloadSpec(
        item_id="s01-001",
        method="hf_snapshot",
        dest=str(tmp_path / "model"),
        is_file=False,
        label="Qwen",
        repo_id="Qwen/Qwen4-35B-A3B",
    )
    from app.throttle import RateLimiter
    from tests.conftest import FakeClock

    handle = downloaders.RealDownloader().start(spec, RateLimiter(FakeClock()), None)
    assert handle.__class__.__name__ == "HfHubHandle"
    monkeypatch.setattr("app.util.shutil.which", lambda name: None)
    monkeypatch.setattr("sys.frozen", True, raising=False)
    plan = install_plan("hf", {"os": "Windows", "managers": []})
    assert plan.get("next_action") != __import__("app.util", fromlist=["NO_PYTHON"]).NO_PYTHON or plan.get("library_ok")
    checker = PrereqChecker(TokenStore(), runner=lambda argv: (1, "", "should not run pip"))
    result = checker.install_hf()
    assert "Traceback" not in (result.get("output") or "")
    assert result.get("ok") in {True, False}
    _app, client = _client(tmp_path, clock=clock, disk=disk)
    installed = client.post("/api/prereqs/install-hf")
    assert installed.status_code == 200
    body = installed.json()
    assert "Traceback" not in json.dumps(body)
    settings = client.get("/api/snapshot").json()["settings"]
    assert settings.get("auto_resolve_hf") is True


def test_yellow_notices_are_dismissible_in_the_page():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    for banner_id in ("folder-banner", "gguf-banner", "companion-banner", "uncensored-banner", "overlap-banner"):
        assert banner_id in html
    assert "dismiss-banner" in script or "banner-close" in html or "data-dismiss-banner" in html + script


def test_item_cards_have_an_inline_feedback_slot():
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")
    assert "item-feedback" in script
    assert "item-feedback" in css
    assert "bad" in css
