import re
import socket
import threading
import time

import pytest
import uvicorn

from app.main import create_app
from tests.conftest import AUTH, make_config
from tests.hub import Hub

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect, sync_playwright

ALL_VIEWS = ("home", "plan", "packs", "catalog", "search", "queue", "manual", "integrity", "backup", "run", "settings")


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch(headless=True)
        yield chromium
        chromium.close()


@pytest.fixture
def ui(tmp_path):
    hub = Hub()
    folder_base = tmp_path / "nas"
    (folder_base / "01-llms").mkdir(parents=True)
    (folder_base / "01-llms" / "note.txt").write_text("hello archive\n", encoding="utf-8")
    def fake_update(url):
        if "catalog.json" in url:
            return {"items": [{"name": "Brand New Model", "src": "acme/brand-new", "method": "hf_snapshot", "kind": "hf", "suite": 1, "tier": "opt", "category": "open_weight_model", "gb": 1, "license": "Apache-2.0"}]}
        if "huggingface.co/api/models" in url:
            return []
        return {"tag_name": "v0.0.0-test", "assets": []}

    def fake_checksum(url, token=None):
        if "tree" in url:
            return [{"type": "file", "path": "model.safetensors", "size": 4, "lfs": {"sha256": "abc123"}}]
        if "/releases/" in url or "releases/tags" in url:
            return {"assets": [{"name": "file.bin", "size": 4, "digest": "sha256:abc123"}]}
        return {"sha": "b" * 40, "oid": "b" * 40}

    config = make_config(
        tmp_path,
        autostart=True,
        fake_polls=100000,
        hf_api_base=hub.origin,
        github_api_base=hub.origin,
        settings={"min_free_gb": 0, "max_concurrent": 1},
        update_fetch=fake_update,
        checksum_fetch=fake_checksum,
    )
    app = create_app(config)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not getattr(server, "started", False) and time.time() < deadline:
        time.sleep(0.05)
    base = f"http://127.0.0.1:{port}"
    yield {"base": base, "nas": folder_base}
    server.should_exit = True
    hub.close()


@pytest.fixture
def page(browser, ui):
    tab = browser.new_page()
    errors = []
    failed = []
    tab.on("pageerror", lambda exc: errors.append(str(exc)))
    tab.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    tab.on("requestfailed", lambda req: failed.append(req.url))
    tab.goto(ui["base"])
    expect(tab.get_by_test_id("stats")).to_contain_text("downloadable", timeout=15000)
    yield tab, errors, failed, ui
    assert errors == []
    assert failed == []
    tab.close()


def test_filters_packs_queue_and_prereqs(page):
    tab, _errors, _failed, ui = page
    expect(tab.get_by_test_id("prereq-git")).to_be_visible()
    expect(tab.get_by_test_id("prereq-curl")).to_be_visible()
    expect(tab.get_by_test_id("add-repo-open")).to_be_visible()
    expect(tab.get_by_text("Copy fix")).to_have_count(0)
    expect(tab.get_by_test_id("prereq-hf")).to_be_visible()
    expect(tab.get_by_test_id("set-token")).to_be_visible()
    tab.get_by_test_id("tab-catalog").click()
    expect(tab.get_by_test_id("section-open_weight_models")).to_be_visible()
    expect(tab.locator("#item-list article.item-row")).to_have_count(0)
    tab.get_by_test_id("maker-filter").select_option("Qwen")
    expect(tab.get_by_test_id("item-list").get_by_text("Qwen4-35B-A3B (BF16 safetensors)")).to_be_visible()
    expect(tab.get_by_test_id("item-list").get_by_text("Qwen4-35B-A3B Q4_K_M GGUF + vision projector", exact=True)).to_be_visible()
    expect(tab.get_by_test_id("item-list").get_by_text("llama.cpp source")).to_have_count(0)
    expect(tab.get_by_test_id("item-list").get_by_text("ComfyUI source")).to_have_count(0)
    tab.get_by_test_id("maker-filter").select_option("all")
    tab.get_by_test_id("suite-filter").select_option("3")
    expect(tab.get_by_test_id("gguf-trap")).to_contain_text("decision head")
    tab.get_by_test_id("search").fill("Qwen4-35B-A3B (BF16")
    tab.get_by_test_id("suite-filter").select_option("all")
    expect(tab.get_by_test_id("item-list").get_by_text("Qwen4-35B-A3B (BF16 safetensors)")).to_be_visible()
    tab.get_by_test_id("search").fill("")
    tab.get_by_test_id("license-filter").select_option("Apache-2.0")
    expect(tab.get_by_text("ComfyUI source")).to_have_count(0)
    expect(tab.get_by_text("bge-m3")).to_have_count(0)
    expect(tab.get_by_test_id("item-list").get_by_text("Qwen3.8-27B", exact=True)).to_be_visible()
    tab.get_by_test_id("tab-packs").click()
    tab.get_by_test_id("pack-category").select_option("open_weight_model")
    expect(tab.get_by_test_id("pack-list").get_by_text("Kimi K3.1 Pro")).to_be_visible()
    tab.get_by_test_id("pack-category").select_option("interface_ui")
    expect(tab.get_by_test_id("pack-list").get_by_text("Kimi K3.1 Pro")).to_have_count(0)
    tab.get_by_test_id("pack-category").select_option("all")
    packs = tab.request.get(ui["base"] + "/api/packs", headers=AUTH).json()["packs"]
    pack = next(row for row in packs if "serving code" in row["title"].lower())
    tab.get_by_test_id(f"space-pack-{pack['id']}").click()
    expect(tab.get_by_test_id("space-result")).to_contain_text("Free space")
    tab.get_by_test_id(f"queue-pack-{pack['id']}").click()
    tab.get_by_test_id("tab-queue").click()
    expect(tab.get_by_test_id("queue-list")).to_contain_text("AnyJev", timeout=10000)
    tab.get_by_test_id("pause-all").click()
    expect(tab.get_by_test_id("queue-list")).to_contain_text("Paused")
    tab.get_by_test_id("resume-all").click()
    expect(tab.get_by_test_id("queue-list")).to_contain_text("Downloading", timeout=10000)
    snap = tab.request.get(ui["base"] + "/api/snapshot", headers=AUTH).json()
    last = snap["queue"][-1]["id"]
    tab.locator(f'[data-action="top"][data-id="{last}"]').click()
    moved = tab.request.get(ui["base"] + "/api/snapshot", headers=AUTH).json()
    assert moved["queue"][0]["id"] == last
    tab.locator("[data-action='cancel']").first.click()
    expect(tab.get_by_test_id("queue-list")).to_contain_text("Cancelled")


def test_settings_manual_and_hashes(page):
    tab, _errors, _failed, ui = page
    tab.get_by_test_id("tab-settings").click()
    tab.get_by_test_id("concurrency").fill("3")
    tab.get_by_test_id("throttle-enabled").check()
    tab.get_by_test_id("throttle-mbps").fill("12")
    tab.get_by_test_id("schedule-enabled").check()
    tab.get_by_test_id("schedule-start").fill("22")
    tab.get_by_test_id("schedule-end").fill("7")
    tab.get_by_test_id("save-settings").click()
    expect(tab.get_by_test_id("settings-status")).to_contain_text("Saved")
    settings = tab.request.get(ui["base"] + "/api/snapshot", headers=AUTH).json()["settings"]
    assert settings["max_concurrent"] == 3
    assert settings["throttle_enabled"] is True
    assert settings["schedule_start_hour"] == 22
    tab.get_by_test_id("preset-name").fill("night")
    tab.get_by_test_id("preset-save").click()
    expect(tab.get_by_test_id("export-status")).to_contain_text("Preset saved")
    tab.get_by_test_id("export-state").click()
    expect(tab.get_by_test_id("export-status")).to_contain_text("Export ready")
    tab.get_by_test_id("tab-manual").click()
    manual = tab.request.get(ui["base"] + "/api/manual", headers=AUTH).json()["items"]
    studio = next(item for item in manual if item["name"].startswith("LM Studio"))
    with tab.expect_response(lambda response: "/api/manual/" in response.url and response.request.method == "POST") as manual_response:
        tab.get_by_test_id(f"manual-{studio['id']}").check()
    assert manual_response.value.ok
    tab.reload()
    expect(tab.get_by_test_id("stats")).to_contain_text("downloadable")
    tab.get_by_test_id("tab-manual").click()
    expect(tab.get_by_test_id(f"manual-{studio['id']}")).to_be_checked()
    tab.locator("[data-testid=manual-list] article", has_text="LM Studio").get_by_role("button", name="Check Latest Version & Size").click()
    expect(tab.get_by_test_id("flash")).to_contain_text("LM Studio")
    if tab.get_by_test_id("install-now-hf").count():
        tab.get_by_test_id("install-now-hf").click()
        expect(tab.get_by_test_id("installer-status")).to_contain_text("finished", timeout=10000)
        expect(tab.get_by_test_id("installer-status")).to_contain_text("huggingface_hub")
    else:
        expect(tab.get_by_test_id("prereq-hf")).to_contain_text("ready")
    tab.get_by_test_id("prereq-hf_login").click()
    expect(tab.get_by_test_id("login-popover")).to_be_visible()
    tab.get_by_test_id("choose-folder").click()
    expect(tab.get_by_test_id("folder-modal")).to_be_visible()
    tab.get_by_test_id("native-picker").click()
    expect(tab.get_by_test_id("folder-message")).to_contain_text("folder browser")
    tab.get_by_test_id("folder-close").click()
    expect(tab.get_by_text("unverified")).to_have_count(0)
    tab.get_by_test_id("tab-integrity").click()
    tab.get_by_test_id("hash-path").fill("01-llms")
    tab.get_by_test_id("hash-generate").click()
    expect(tab.get_by_test_id("hash-result")).to_contain_text("Generated")
    tab.get_by_test_id("hash-verify").click()
    expect(tab.get_by_test_id("hash-result")).to_contain_text("Verified")
    tab.get_by_test_id("tab-settings").click()
    expect(tab.get_by_test_id("hf-token-link")).to_have_attribute("href", "https://huggingface.co/settings/tokens")
    expect(tab.get_by_test_id("gated-list")).to_contain_text("LTX-2.5")
    tab.get_by_test_id("tab-packs").click()
    kimi = next(row for row in tab.request.get(ui["base"] + "/api/packs", headers=AUTH).json()["packs"] if "Kimi" in row["title"])
    tab.get_by_test_id(f"inspect-pack-{kimi['id']}").click()
    expect(tab.get_by_test_id("pack-modal")).to_be_visible()
    expect(tab.get_by_test_id("pack-modal-body")).to_contain_text("Kimi")
    tab.get_by_test_id("pack-modal-close").click()
    tab.get_by_test_id("check-updates").click()
    expect(tab.get_by_test_id("updates-drawer")).to_contain_text("Brand New Model", timeout=10000)
    apply_box = tab.get_by_test_id("updates-apply").bounding_box()
    list_box = tab.get_by_test_id("updates-list").bounding_box()
    assert apply_box and list_box and apply_box["y"] < list_box["y"]
    tab.get_by_test_id("updates-apply").click()
    expect(tab.get_by_test_id("updates-progress-wrap")).to_be_visible()
    expect(tab.get_by_test_id("updates-status")).to_contain_text("Catalog update finished", timeout=10000)
    expect(tab.get_by_test_id("updates-drawer")).to_be_hidden(timeout=5000)
    tab.get_by_test_id("tab-catalog").click()
    tab.get_by_test_id("search").fill("Brand New Model")
    expect(tab.get_by_test_id("item-list")).to_contain_text("Brand New Model")


def test_add_repo_inspect_save_queue_edit_delete(page):
    tab, _errors, _failed, ui = page
    tab.get_by_test_id("add-repo-open").click()
    expect(tab.get_by_test_id("add-repo-panel")).to_be_visible()
    tab.get_by_test_id("add-repo-query").fill("acme/demo-gguf")
    tab.get_by_test_id("add-repo-inspect").click()
    expect(tab.get_by_test_id("add-repo-name")).to_have_value("Demo GGUF", timeout=15000)
    expect(tab.get_by_test_id("add-repo-license")).to_have_value("apache-2.0")
    expect(tab.get_by_test_id("add-repo-gated")).to_be_checked()
    expect(tab.get_by_test_id("add-repo-category")).to_have_value("open_weight_model")
    tab.locator("input[name=filepick][value='model-Q4_K_M.gguf']").check()
    tab.get_by_test_id("add-repo-suite").select_option("1")
    tab.get_by_test_id("add-repo-pack").select_option("__new__")
    expect(tab.get_by_test_id("add-repo-new-pack")).to_be_visible()
    tab.get_by_test_id("add-repo-new-pack").fill("Nightly experiments")
    tab.get_by_test_id("add-repo-save-queue").click()
    expect(tab.get_by_test_id("custom-item-list")).to_contain_text("Demo GGUF", timeout=10000)
    tab.get_by_test_id("tab-catalog").click()
    tab.get_by_test_id("section-custom").click()
    tab.get_by_test_id("maker-custom-Other").click()
    expect(tab.get_by_test_id("item-list").get_by_text("Demo GGUF")).to_be_visible()
    tab.get_by_test_id("section-open_weight_models").click()
    tab.get_by_test_id("maker-open_weight_models-Other").click()
    expect(tab.get_by_test_id("item-list").get_by_text("Demo GGUF").first).to_be_visible()
    tab.get_by_test_id("add-repo-open").click()
    tab.get_by_test_id("tab-queue").click()
    expect(tab.get_by_test_id("queue-list")).to_contain_text("Demo GGUF")
    tab.get_by_test_id("add-repo-open").click()
    tab.locator("[data-testid^=custom-edit-]").click()
    tab.get_by_test_id("add-repo-name").fill("Demo GGUF Q4 edited")
    tab.get_by_test_id("add-repo-save").click()
    expect(tab.get_by_test_id("custom-item-list")).to_contain_text("Demo GGUF Q4 edited")
    tab.locator("[data-testid^=custom-delete-]").first.click()
    tab.locator("[data-testid^=custom-delete-confirm-]").click()
    expect(tab.get_by_test_id("custom-item-list")).to_contain_text("No custom repos")
    items = tab.request.get(ui["base"] + "/api/items?q=Demo%20GGUF", headers=AUTH).json()
    assert items["count"] == 0


def test_v4_settings_revisions_manifest_and_batch(page):
    tab, _errors, _failed, ui = page
    tab.get_by_test_id("tab-settings").click()
    expect(tab.get_by_test_id("auto-verify-checksums")).to_be_checked()
    tab.get_by_test_id("checksum-max-retries").fill("4")
    tab.get_by_test_id("post-queue-hook").select_option("webhook_only")
    tab.get_by_test_id("desktop-notifications").check()
    tab.get_by_test_id("save-settings").click()
    expect(tab.get_by_test_id("settings-status")).to_contain_text("Saved")
    settings = tab.request.get(ui["base"] + "/api/snapshot", headers=AUTH).json()["settings"]
    assert settings["auto_verify_checksums"] is True
    assert settings["checksum_max_retries"] == 4
    assert settings["post_queue_hook"] == "webhook_only"
    tab.get_by_test_id("notify-test").click()
    expect(tab.get_by_test_id("notify-status")).to_contain_text("Desktop", timeout=10000)
    tab.get_by_test_id("tab-queue").click()
    expect(tab.get_by_test_id("queue-verify-line")).to_contain_text("Auto-verify upstream checksums: on")
    expect(tab.get_by_test_id("queue-verify-line")).to_contain_text("4")
    tab.get_by_test_id("shutdown-armed").check()
    expect(tab.get_by_test_id("shutdown-armed")).to_be_checked()
    armed = tab.request.get(ui["base"] + "/api/snapshot", headers=AUTH).json()["settings"]["shutdown_armed"]
    assert armed is True
    tab.get_by_test_id("tab-packs").click()
    catalog = {row["id"]: row for row in tab.request.get(ui["base"] + "/api/items", headers=AUTH).json()["items"]}
    packs = tab.request.get(ui["base"] + "/api/packs", headers=AUTH).json()["packs"]
    methods = {"hf_snapshot", "hf_files", "git", "docker"}
    pack = next(row for row in packs if any(catalog.get(item_id, {}).get("method") in methods for item_id in row.get("item_ids") or []))
    target = next(item_id for item_id in pack["item_ids"] if catalog.get(item_id, {}).get("method") in methods)
    tab.get_by_test_id(f"inspect-pack-{pack['id']}").click()
    expect(tab.get_by_test_id("pack-verify-status")).to_contain_text("Auto-verify")
    pin = "a" * 40
    tab.get_by_test_id(f"pack-revision-input-{target}").fill(pin)
    tab.get_by_test_id(f"pack-pin-{target}").click()
    expect(tab.get_by_test_id("flash")).to_contain_text("Revision pinned", timeout=10000)
    tab.get_by_test_id(f"pack-drift-{target}").click()
    expect(tab.get_by_test_id(f"pack-drift-badge-{target}")).to_contain_text("Upstream moved", timeout=15000)
    tab.get_by_test_id("pack-modal-close").click()
    folder = ui["nas"] / "01-llms" / "Qwen4-35B-A3B"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "weights.bin").write_bytes(b"qwen-weights")
    tab.get_by_test_id("tab-integrity").click()
    tab.get_by_test_id("export-manifest").click()
    expect(tab.get_by_test_id("manifest-result")).to_contain_text("ARCHIVE-MANIFEST.json", timeout=15000)
    tab.get_by_test_id("offline-verify").click()
    expect(tab.get_by_test_id("manifest-result")).to_contain_text("Offline verify passed", timeout=15000)
    tab.get_by_test_id("add-repo-open").click()
    tab.get_by_test_id("add-mode-batch").click()
    expect(tab.get_by_test_id("batch-panel")).to_be_visible()
    tab.get_by_test_id("batch-text").fill("acme/demo-gguf\nnot a repo\nacme/demo-gguf\nhttps://github.com/acme/tool\n")
    tab.get_by_test_id("batch-suite").select_option("1")
    tab.get_by_test_id("batch-category").select_option("open_weight_model")
    tab.get_by_test_id("batch-tier").select_option("opt")
    tab.get_by_test_id("batch-inspect").click()
    expect(tab.get_by_test_id("batch-line-1")).to_contain_text("valid", timeout=15000)
    expect(tab.get_by_test_id("batch-line-2")).to_contain_text("invalid")
    expect(tab.get_by_test_id("batch-line-3")).to_contain_text("duplicate")
    expect(tab.get_by_test_id("batch-line-4")).to_contain_text("valid")
    tab.get_by_test_id("batch-save").click()
    expect(tab.get_by_test_id("batch-status")).to_contain_text("Saved 2", timeout=15000)
    expect(tab.get_by_test_id("custom-item-list")).to_contain_text("Demo GGUF")


def test_v4_checksum_mismatch_retry_in_the_queue(browser, tmp_path):
    bad = "ab" * 32

    def fetch(url, token=None):
        return {"assets": [{"name": "payload.bin", "size": 20, "digest": "sha256:" + bad}]}

    config = make_config(
        tmp_path,
        autostart=True,
        fake_polls=1,
        checksum_fetch=fetch,
        settings={"checksum_max_retries": 1, "min_free_gb": 0, "max_concurrent": 1, "auto_verify_checksums": True},
    )
    app = create_app(config)
    app.state.custom.add_item(
        {
            "id": "custom-checksum",
            "name": "Checksum payload",
            "suite": 10,
            "tier": "opt",
            "kind": "web",
            "method": "http",
            "src": "https://github.com/acme/tool/releases/download/v1/payload.bin",
            "license": "Unknown",
            "gb": 0.001,
            "size_bytes_est": 20,
            "note": "checksum e2e",
            "include": [],
            "exclude": [],
            "relpath": "10-glue/custom/payload/payload.bin",
            "download_url": "https://github.com/acme/tool/releases/download/v1/payload.bin",
            "started": False,
            "estimated": False,
            "gated": False,
            "custom": True,
            "category": "custom",
            "packages": [],
            "docker_image": None,
        }
    )
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not getattr(server, "started", False) and time.time() < deadline:
        time.sleep(0.05)
    app.state.queue.enqueue(["custom-checksum"], confirm_space=True)
    deadline = time.time() + 20
    while time.time() < deadline:
        record = app.state.state.record("custom-checksum")
        if record.get("status") == "failed" and record.get("checksum_status") == "mismatch":
            break
        time.sleep(0.1)
    record = app.state.state.record("custom-checksum")
    assert record["checksum_status"] == "mismatch"
    assert record["checksum_retries"] == 1
    assert len(record["checksum_mismatch_history"]) == 2
    assert bad in record["error"]
    tab = browser.new_page()
    errors = []
    failed = []
    tab.on("pageerror", lambda exc: errors.append(str(exc)))
    tab.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    tab.on("requestfailed", lambda req: failed.append(req.url))
    tab.goto(f"http://127.0.0.1:{port}")
    expect(tab.get_by_test_id("stats")).to_contain_text("downloadable", timeout=15000)
    tab.get_by_test_id("tab-queue").click()
    expect(tab.get_by_test_id("checksum-badge-custom-checksum")).to_contain_text("Checksum mismatch", timeout=10000)
    expect(tab.get_by_test_id("queue-list")).to_contain_text("expected")
    expect(tab.get_by_test_id("queue-list")).to_contain_text("actual")
    assert errors == []
    assert failed == []
    tab.close()
    server.should_exit = True


def test_filters_tabs_and_modals(page):
    tab, _errors, _failed, ui = page
    script = tab.locator("script[src*='app.js']").get_attribute("src")
    style = tab.locator("link[href*='styles.css']").get_attribute("href")
    assert script and "v=18" in script
    assert style and "v=18" in style

    tab.get_by_test_id("tab-catalog").click()
    expect(tab.get_by_test_id("filter-count")).to_have_text("Showing 289 of 289")
    for select_id in ("maker-filter", "model-filter", "section-filter"):
        labels = tab.get_by_test_id(select_id).locator("option").all_text_contents()
        assert labels
        assert all(not label.endswith("(0)") for label in labels)
    tab.get_by_test_id("maker-filter").select_option("Qwen")
    tab.get_by_test_id("model-filter").select_option("Qwen3")
    expect(tab.get_by_test_id("item-list").get_by_text("Qwen3-Coder-Next", exact=True)).to_be_visible()
    expect(tab.get_by_test_id("item-list").get_by_text("Qwen4-35B-A3B (BF16 safetensors)")).to_have_count(0)
    expect(tab.get_by_test_id("item-list").get_by_text("qwen_3_4b", exact=False).first).to_be_visible()
    # A maker with no Qwen3 rows resets the model filter. DeepSeek keeps Qwen3, because a
    # DeepSeek-distilled Qwen3 model lists DeepSeek as a related maker.
    tab.get_by_test_id("maker-filter").select_option("Mistral")
    expect(tab.get_by_test_id("model-filter")).to_have_value("all")
    tab.get_by_test_id("maker-filter").select_option("DeepSeek")
    tab.get_by_test_id("model-filter").select_option("all")
    expect(tab.get_by_test_id("item-list").get_by_text("DeepSeek V4", exact=False).first).to_be_visible()
    expect(tab.get_by_test_id("item-list").get_by_text("Qwen3-Coder-Next")).to_have_count(0)
    tab.get_by_test_id("clear-filters").click()
    expect(tab.get_by_test_id("filter-count")).to_have_text("Showing 289 of 289")
    expect(tab.get_by_test_id("maker-filter")).to_have_value("all")
    expect(tab.get_by_test_id("model-filter")).to_have_value("all")

    tab.get_by_test_id("model-filter").select_option("FLUX.2")
    expect(tab.get_by_test_id("item-list").get_by_text("FLUX.2 klein 4B diffusion model")).to_be_visible()
    expect(tab.get_by_test_id("item-list").get_by_text("FLUX.2 klein 4B text encoder", exact=False)).to_be_visible()
    expect(tab.get_by_test_id("item-list").get_by_text("FLUX.2 klein 4B VAE")).to_be_visible()
    expect(tab.get_by_test_id("item-list").get_by_text("Wan 2.2 T2V A14B")).to_have_count(0)
    tab.get_by_test_id("clear-filters").click()

    tab.get_by_test_id("search").fill("bartowski")
    expect(tab.get_by_test_id("item-list").get_by_text("Nanbeige4.3-33B Q4_K_M GGUF")).to_be_visible()
    expect(tab.get_by_test_id("filter-count")).to_have_text("Showing 1 of 289")
    tab.get_by_test_id("search").fill("unsloth")
    expect(tab.get_by_test_id("item-list").get_by_text("Gemma 4 31B Q4_K_M GGUF")).to_be_visible()
    tab.get_by_test_id("clear-filters").click()

    tab.get_by_test_id("suite-filter").select_option("7")
    expect(tab.get_by_test_id("companion-warning")).to_be_visible()
    tab.get_by_test_id("tier-filter").select_option("core")
    tab.get_by_test_id("status-filter").select_option("not_started")
    expect(tab.get_by_test_id("filter-count")).not_to_have_text("Showing 289 of 289")
    expect(tab.get_by_test_id("filter-count")).not_to_have_text("Showing 0 of 289")
    tab.get_by_test_id("clear-filters").click()
    tab.get_by_test_id("status-filter").select_option("started")
    expect(tab.get_by_test_id("filter-count")).to_have_text("Showing 0 of 289")
    tab.get_by_test_id("clear-filters").click()
    tab.get_by_test_id("section-filter").select_option("knowledge")
    expect(tab.get_by_test_id("item-list").get_by_text("Wikipedia English", exact=False).first).to_be_visible()
    expect(tab.get_by_test_id("item-list").get_by_text("Qwen4-35B-A3B (BF16 safetensors)")).to_have_count(0)
    tab.get_by_test_id("license-filter").select_option("Apache-2.0")
    tab.get_by_test_id("clear-filters").click()
    tab.get_by_test_id("category-pill-open_weight_model").click()
    expect(tab.get_by_test_id("filter-count")).not_to_have_text("Showing 289 of 289")
    tab.get_by_test_id("category-pill-all").click()
    expect(tab.get_by_test_id("filter-count")).to_have_text("Showing 289 of 289")

    for name in ALL_VIEWS:
        tab.get_by_test_id(f"tab-{name}").click()
        expect(tab.locator(f"main section[data-view='{name}']")).to_be_visible()
        expect(tab.get_by_test_id(f"tab-{name}")).to_have_attribute("aria-current", "page")
        assert tab.evaluate("() => location.hash") == f"#{name}"

    tab.get_by_test_id("tab-packs").click()
    expect(tab.get_by_test_id("pack-count")).to_contain_text("Showing")
    tab.get_by_test_id("pack-maker").select_option("Qwen")
    expect(tab.get_by_test_id("pack-list").get_by_text("Kimi K3.1 Pro")).to_have_count(0)
    expect(tab.get_by_test_id("pack-list").locator("article").first).to_be_visible()
    tab.get_by_test_id("clear-pack-filters").click()
    expect(tab.get_by_test_id("pack-maker")).to_have_value("all")
    packs = tab.request.get(ui["base"] + "/api/packs", headers=AUTH).json()["packs"]
    tab.get_by_test_id(f"inspect-pack-{packs[0]['id']}").click()
    expect(tab.get_by_test_id("pack-modal")).to_be_visible()
    tab.get_by_test_id("pack-modal-close").click()
    expect(tab.get_by_test_id("pack-modal")).to_be_hidden()

    tab.get_by_test_id("add-repo-open").click()
    expect(tab.get_by_test_id("add-repo-panel")).to_be_visible()
    tab.get_by_test_id("add-repo-close").click()
    expect(tab.get_by_test_id("add-repo-panel")).to_be_hidden()
    tab.get_by_test_id("choose-folder").click()
    expect(tab.get_by_test_id("folder-modal")).to_be_visible()
    tab.get_by_test_id("folder-close").click()
    expect(tab.get_by_test_id("folder-modal")).to_be_hidden()
    tab.get_by_test_id("prereq-hf_login").click()
    expect(tab.get_by_test_id("login-popover")).to_be_visible()
    tab.get_by_test_id("login-close").click()
    expect(tab.get_by_test_id("login-popover")).to_be_hidden()
    tab.get_by_test_id("check-updates").click()
    expect(tab.get_by_test_id("updates-drawer")).to_be_visible()
    tab.get_by_test_id("updates-close").click()
    expect(tab.get_by_test_id("updates-drawer")).to_be_hidden()
    tab.get_by_test_id("tab-integrity").click()
    expect(tab.get_by_test_id("hash-generate")).to_be_visible()
    tab.get_by_test_id("tab-settings").click()
    expect(tab.get_by_test_id("hf-token-link")).to_be_visible()
    expect(tab.get_by_test_id("gated-list")).to_contain_text("LTX-2.5")
    tab.get_by_test_id("tab-queue").click()
    expect(tab.get_by_test_id("queue-list")).to_contain_text("The queue is empty")
    tab.get_by_test_id("tab-manual").click()
    expect(tab.get_by_test_id("manual-list")).to_contain_text("LM Studio")


def _layout(tab, script, arg=None):
    if arg is None:
        return tab.evaluate(script)
    return tab.evaluate(script, arg)


def test_layout_bars_share_container_bounds(page):
    """Filter rows, chrome, and the queue-anyway bar share one centered column."""
    tab, _errors, _failed, _ui = page
    problems = []

    def check(ok, message):
        if not ok:
            problems.append(message)

    def box(selector):
        return _layout(
            tab,
            """(selector) => {
                const el = document.querySelector(selector);
                if (!el) return null;
                const r = el.getBoundingClientRect();
                return {left: r.left, right: r.right, width: r.width, top: r.top};
            }""",
            selector,
        )

    def edges(selector):
        return _layout(
            tab,
            """(selector) => {
                const el = document.querySelector(selector);
                const parent = el.getBoundingClientRect();
                const kids = [...el.children].filter((kid) => kid.getBoundingClientRect().height > 0);
                const first = kids[0].getBoundingClientRect();
                const last = kids[kids.length - 1].getBoundingClientRect();
                return {
                    left: parent.left,
                    right: parent.right,
                    firstLeft: first.left,
                    lastRight: last.right,
                    kidCount: kids.length,
                };
            }""",
            selector,
        )

    def same_column(name, target, header, width):
        if not target:
            check(False, f"{width}: missing {name}")
            return
        check(abs(target["left"] - header["left"]) <= 1.5, f"{width}: {name} left {target['left']} != header {header['left']}")
        check(abs(target["right"] - header["right"]) <= 1.5, f"{width}: {name} right {target['right']} != header {header['right']}")

    def fills_row(name, selector, width):
        edge = edges(selector)
        gap = edge["right"] - edge["lastRight"]
        lead = edge["firstLeft"] - edge["left"]
        check(abs(lead) <= 1.5, f"{width}: {name} starts {lead}px inside the row")
        check(gap <= 2, f"{width}: {name} leaves {gap:.1f}px empty on the right ({edge['kidCount']} controls)")

    def checkbox_hugs_label(element_id, width):
        info = _layout(
            tab,
            """(elementId) => {
                const input = document.getElementById(elementId);
                const label = input.closest("label");
                const text = [...label.childNodes].find((node) => node.nodeType === Node.TEXT_NODE && node.textContent.trim());
                const range = document.createRange();
                range.selectNodeContents(text);
                const ir = input.getBoundingClientRect();
                const tr = range.getBoundingClientRect();
                return {inputWidth: ir.width, gap: tr.left - ir.right, sameLine: Math.abs((ir.top + ir.height / 2) - (tr.top + tr.height / 2)) < 14};
            }""",
            element_id,
        )
        check(info["inputWidth"] < 28, f"{width}: #{element_id} checkbox is {info['inputWidth']:.0f}px wide")
        check(info["sameLine"] and 0 <= info["gap"] < 20, f"{width}: #{element_id} label gap is {info['gap']:.1f}px")

    def actions_span_row(row_selector, width):
        info = _layout(
            tab,
            """(selector) => {
                const row = document.querySelector(selector);
                const actions = row.querySelector(":scope > .actions");
                const rowBox = row.getBoundingClientRect();
                const actionBox = actions.getBoundingClientRect();
                const style = getComputedStyle(row);
                const inset = parseFloat(style.paddingRight) + parseFloat(style.borderRightWidth);
                return {slack: rowBox.right - actionBox.right - inset};
            }""",
            row_selector,
        )
        check(abs(info["slack"]) <= 2, f"{width}: {row_selector} actions stop {info['slack']:.1f}px before the row edge")

    tab.get_by_test_id("tab-catalog").click()
    tab.get_by_test_id("maker-filter").select_option("Qwen")
    expect(tab.locator("article.item-row").first).to_be_visible()
    tab.locator("[data-action='queue-item']").first.click()
    tab.get_by_test_id("tab-queue").click()
    expect(tab.locator("article.queue-row").first).to_be_visible(timeout=10000)

    for width, height in ((1440, 900), (1280, 800), (900, 800)):
        tab.set_viewport_size({"width": width, "height": height})
        tab.get_by_test_id("tab-packs").click()
        header = box("header.top")
        nav = box("nav.tabs")
        if width > 900:
            check(nav is not None and nav["right"] <= box("main")["left"] + 1, f"{width}: the sidebar overlaps the main column")
        else:
            same_column("tabs", nav, header, width)
        same_column("main", box("main"), header, width)
        same_column("prereq bar", box("#prereq-bar"), header, width)
        same_column("stats", box("#stats"), header, width)
        same_column("packs filters", box("section[data-view='packs'] .filters"), header, width)
        fills_row("packs filters", "section[data-view='packs'] .filters", width)

        tab.get_by_test_id("tab-catalog").click()
        bars = tab.locator("section[data-view='catalog'] .filters")
        expect(bars).to_have_count(2)
        same_column("catalog filters 1", box("section[data-view='catalog'] .filters"), header, width)
        same_column("catalog filters 2", box("section[data-view='catalog'] .filters ~ .filters"), header, width)
        fills_row("catalog maker row", "section[data-view='catalog'] .filters", width)
        fills_row("catalog suite row", "section[data-view='catalog'] .filters ~ .filters", width)
        actions_span_row("article.item-row", width)

        for name in ALL_VIEWS:
            tab.get_by_test_id(f"tab-{name}").click()
            overflow = tab.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
            check(overflow <= 1, f"{width}: {name} horizontal overflow {overflow}px")

        tab.get_by_test_id("tab-queue").click()
        actions_span_row("article.queue-row", width)
        checkbox_hugs_label("shutdown-armed", width)
        tab.evaluate("document.getElementById('queue-anyway-row').hidden = false")
        same_column("queue anyway", box("#queue-anyway-row"), header, width)

        tab.get_by_test_id("tab-settings").click()
        checkbox_hugs_label("throttle-enabled", width)

        tab.get_by_test_id("add-repo-open").click()
        tab.evaluate("document.getElementById('inspect-fields').hidden = false")
        suite_grid = _layout(
            tab,
            """() => {
                const grid = document.getElementById("add-repo-suite").closest("div");
                const parent = grid.getBoundingClientRect();
                const kids = [...grid.children].filter((kid) => kid.getBoundingClientRect().height > 0);
                const last = kids[kids.length - 1].getBoundingClientRect();
                const first = kids[0].getBoundingClientRect();
                return {left: parent.left, right: parent.right, firstLeft: first.left, lastRight: last.right, kidCount: kids.length};
            }""",
        )
        check(suite_grid["kidCount"] == 4, f"{width}: add repo grid has {suite_grid['kidCount']} fields")
        check(abs(suite_grid["firstLeft"] - suite_grid["left"]) <= 1.5, f"{width}: add repo grid is inset")
        check(suite_grid["right"] - suite_grid["lastRight"] <= 2, f"{width}: add repo grid leaves {suite_grid['right'] - suite_grid['lastRight']:.1f}px empty")
        tab.get_by_test_id("add-repo-close").click()

    assert problems == [], "\n".join(problems)


def test_v51_alert_schedule_agent_switch_and_check_now(page):
    tab, _errors, _failed, ui = page
    tab.get_by_test_id("tab-settings").click()
    expect(tab.get_by_test_id("drift-check-hours")).to_have_value("24")
    expect(tab.get_by_test_id("agent-queue-enabled")).not_to_be_checked()
    tab.get_by_test_id("drift-check-hours").fill("12")
    tab.get_by_test_id("agent-queue-enabled").check()
    tab.get_by_test_id("save-settings").click()
    expect(tab.get_by_test_id("settings-status")).to_contain_text("Saved")
    settings = tab.request.get(ui["base"] + "/api/snapshot", headers=AUTH).json()["settings"]
    assert settings["drift_check_hours"] == 12 and settings["agent_queue_enabled"] is True
    tab.get_by_test_id("agent-queue-enabled").uncheck()
    tab.get_by_test_id("save-settings").click()
    expect(tab.get_by_test_id("settings-status")).to_contain_text("Saved")
    tab.get_by_test_id("tab-integrity").click()
    expect(tab.get_by_test_id("drift-watch-status")).to_contain_text("No check has run yet", timeout=10000)
    tab.get_by_test_id("drift-watch-run").click()
    expect(tab.get_by_test_id("drift-watch-status")).to_contain_text("changed upstream", timeout=15000)


# ----- Version 9 shell: Home, setup guide, plan, proof, backup, run, settings, sign-in -----


def _serve(config):
    app = create_app(config)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not getattr(server, "started", False) and time.time() < deadline:
        time.sleep(0.05)
    return app, server, f"http://127.0.0.1:{port}"


def _watch(tab):
    errors = []
    failed = []
    tab.on("pageerror", lambda exc: errors.append(str(exc)))
    tab.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    tab.on("requestfailed", lambda req: failed.append(req.url))
    return errors, failed


def _drop_status(errors, *codes):
    errors[:] = [line for line in errors if not any(f"status of {code}" in line for code in codes)]


def test_v9_home_is_the_landing_view(page):
    tab, _errors, _failed, _ui = page
    expect(tab.locator("main section[data-view='home']")).to_be_visible()
    expect(tab.get_by_test_id("tab-home")).to_have_attribute("aria-current", "page")
    expect(tab.get_by_test_id("check-folder")).to_have_attribute("data-done", "true")
    expect(tab.get_by_test_id("check-queued")).to_have_attribute("data-done", "false")
    expect(tab.get_by_test_id("home-storage")).to_contain_text("downloaded")
    expect(tab.get_by_test_id("home-counts")).to_contain_text("0")
    expect(tab.get_by_test_id("home-alerts")).to_be_visible()
    expect(tab.get_by_test_id("wizard")).to_be_hidden()
    tab.get_by_test_id("quick-run").click()
    expect(tab.locator("main section[data-view='run']")).to_be_visible()
    tab.go_back()
    expect(tab.locator("main section[data-view='home']")).to_be_visible()


def test_v9_plan_a_drive_and_queue(page):
    tab, errors, _failed, ui = page
    tab.get_by_test_id("tab-plan").click()
    expect(tab.get_by_test_id("recipe-essentials-256")).to_be_visible(timeout=10000)
    expect(tab.get_by_test_id("recipe-essentials-256")).to_contain_text("models")
    tab.get_by_test_id("recipe-plan-essentials-256").click()
    expect(tab.get_by_test_id("recipe-status")).to_contain_text("256 GB Essentials", timeout=15000)
    expect(tab.locator("[data-testid^=plan-row-]").first).to_be_visible(timeout=10000)
    expect(tab.locator("[data-testid^=starter-queue-]").first).to_be_visible(timeout=10000)
    tab.get_by_test_id("plan-drive-gb").fill("3")
    tab.get_by_test_id("plan-run").click()
    expect(tab.locator("[data-testid^=plan-row-]").first).to_be_visible(timeout=10000)
    expect(tab.get_by_test_id("plan-queue")).to_be_enabled()
    tab.get_by_test_id("plan-queue").click()
    status = tab.get_by_test_id("plan-queue-status")
    expect(status).to_contain_text(re.compile("Queued|Queue anyway"), timeout=10000)
    if tab.get_by_test_id("plan-queue-anyway").is_visible():
        tab.get_by_test_id("plan-queue-anyway").click()
    expect(status).to_contain_text("Queued", timeout=10000)
    queue = tab.request.get(ui["base"] + "/api/snapshot", headers=AUTH).json()["queue"]
    assert queue
    _drop_status(errors, 409)


def test_v9_bom_export_and_verify(page):
    tab, _errors, _failed, _ui = page
    tab.get_by_test_id("tab-integrity").click()
    expect(tab.get_by_test_id("bom-status")).to_contain_text("Not exported yet", timeout=10000)
    tab.get_by_test_id("bom-export").click()
    expect(tab.get_by_test_id("bom-status")).to_contain_text("component", timeout=15000)
    tab.get_by_test_id("bom-verify").click()
    expect(tab.get_by_test_id("bom-status")).to_contain_text("Valid", timeout=10000)
    expect(tab.get_by_test_id("pickle-summary")).not_to_be_empty()
    # A new archive in v9 stops a pickle whose scan finds code that runs on load, and nothing else.
    expect(tab.get_by_test_id("policy-summary")).to_contain_text("pickle scan finds code that runs on load")


def test_v9_dedupe_scan_lists_copies(page):
    tab, _errors, _failed, ui = page
    for name in ("dup-a.bin", "dup-b.bin"):
        (ui["nas"] / "01-llms" / name).write_bytes(b"x" * 4096)
    tab.get_by_test_id("tab-backup").click()
    tab.get_by_test_id("dedupe-min-mb").fill("0")
    tab.get_by_test_id("dedupe-scan").click()
    expect(tab.get_by_test_id("dedupe-status")).to_contain_text("group(s) of copies", timeout=15000)
    expect(tab.locator("[data-testid^=dedupe-group-]").first).to_be_visible()
    expect(tab.get_by_test_id("dedupe-apply-selected")).to_be_visible()


def test_v9_run_models_lists_gguf_and_llamacpp_command(page):
    tab, _errors, _failed, ui = page
    items = tab.request.get(ui["base"] + "/api/items", headers=AUTH).json()["items"]
    item = next(
        row for row in items
        if "GGUF" in row["name"] and row.get("relpath") and "." not in row["relpath"].replace("\\", "/").split("/")[-1]
    )
    folder = ui["nas"] / item["relpath"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "test-Q4_K_M.gguf").write_bytes(b"GGUF" + b"\0" * 64)
    assert tab.request.post(ui["base"] + f"/api/items/{item['id']}/on-nas", headers=AUTH, data={"enabled": True}).ok
    tab.get_by_test_id("tab-run").click()
    expect(tab.get_by_test_id(f"run-item-{item['id']}")).to_be_visible(timeout=10000)
    expect(tab.get_by_test_id("run-runtimes")).to_contain_text("Ollama")
    tab.get_by_test_id(f"run-llamacpp-{item['id']}-0").click()
    expect(tab.get_by_test_id(f"run-result-{item['id']}")).to_contain_text("Nothing was started", timeout=10000)
    expect(tab.get_by_test_id(f"run-command-{item['id']}")).to_contain_text("llama-server")


def test_v9_settings_save_new_fields(page):
    tab, _errors, _failed, ui = page
    tab.get_by_test_id("tab-settings").click()
    expect(tab.get_by_test_id("scan-pickles")).to_be_checked()
    expect(tab.get_by_test_id("edition-status")).to_contain_text("Free edition", timeout=10000)
    expect(tab.get_by_test_id("edition-status")).to_contain_text("License policy is off")
    expect(tab.get_by_test_id("team-status")).to_contain_text("Team mode is off")
    tab.get_by_test_id("scan-pickles").uncheck()
    tab.get_by_test_id("lmstudio-models-dir").fill(str(ui["nas"] / "lmstudio-models"))
    tab.get_by_test_id("catalog-feed-url").fill("https://example.com/catalog-feed.json")
    tab.get_by_test_id("team-session-hours").fill("8")
    tab.get_by_test_id("save-settings").click()
    expect(tab.get_by_test_id("settings-status")).to_contain_text("Saved")
    settings = tab.request.get(ui["base"] + "/api/snapshot", headers=AUTH).json()["settings"]
    assert settings["scan_pickles"] is False
    assert settings["lmstudio_models_dir"] == str(ui["nas"] / "lmstudio-models")
    assert settings["catalog_feed_url"] == "https://example.com/catalog-feed.json"
    assert settings["team_session_hours"] == 8


def _fresh_folder_server(tmp_path):
    return _serve(make_config(tmp_path, autostart=False, base_dir_chosen=False, settings={"min_free_gb": 0}))


def test_v9_setup_guide_can_be_skipped(browser, tmp_path):
    _app, server, base = _fresh_folder_server(tmp_path)
    tab = browser.new_page()
    errors, failed = _watch(tab)
    try:
        tab.goto(base)
        expect(tab.get_by_test_id("wizard")).to_be_visible(timeout=15000)
        expect(tab.get_by_test_id("wizard-step-1")).to_be_visible()
        expect(tab.get_by_test_id("wizard-next")).to_be_disabled()
        tab.keyboard.press("Escape")
        expect(tab.get_by_test_id("wizard")).to_be_hidden()
        # The guide loads the starter packs when it opens. A reload while that request is
        # still running cancels it, which the browser reports as a failed request.
        tab.wait_for_load_state("networkidle")
        tab.reload()
        expect(tab.get_by_test_id("home-checklist")).to_be_visible(timeout=15000)
        expect(tab.get_by_test_id("check-folder")).to_have_attribute("data-done", "false")
        expect(tab.get_by_test_id("wizard")).to_be_hidden()
        tab.get_by_test_id("open-wizard").click()
        expect(tab.get_by_test_id("wizard")).to_be_visible()
        tab.get_by_test_id("wizard-skip").click()
        expect(tab.get_by_test_id("wizard")).to_be_hidden()
        assert errors == []
        assert failed == []
    finally:
        tab.close()
        server.should_exit = True


def test_v9_setup_guide_queues_a_starter_set(browser, tmp_path):
    _app, server, base = _fresh_folder_server(tmp_path)
    tab = browser.new_page()
    errors, failed = _watch(tab)
    try:
        tab.goto(base)
        expect(tab.get_by_test_id("wizard")).to_be_visible(timeout=15000)
        tab.get_by_test_id("wizard-use-default").click()
        expect(tab.get_by_test_id("wizard-step-2")).to_be_visible(timeout=10000)
        packs = tab.request.get(base + "/api/starter-packs", headers=AUTH).json()["packs"]
        smallest = min(packs, key=lambda pack: pack["download_gb"])
        tab.get_by_test_id(f"wizard-pack-{smallest['id']}").check()
        tab.get_by_test_id("wizard-next").click()
        expect(tab.get_by_test_id("wizard-step-3")).to_be_visible()
        expect(tab.get_by_test_id("wizard-summary")).to_contain_text(smallest["title"])
        tab.get_by_test_id("wizard-queue").click()
        tab.wait_for_function(
            "() => document.getElementById('wizard').hidden || !document.getElementById('wizard-queue-anyway').hidden",
            timeout=15000,
        )
        anyway = tab.get_by_test_id("wizard-queue-anyway")
        if anyway.is_visible():
            anyway.click()
        expect(tab.get_by_test_id("wizard")).to_be_hidden(timeout=10000)
        expect(tab.locator("main section[data-view='home']")).to_be_visible()
        snap = tab.request.get(base + "/api/snapshot", headers=AUTH).json()
        assert snap["base_dir_chosen"] is True
        assert snap["queue"]
        _drop_status(errors, 409)
        assert errors == []
        assert failed == []
    finally:
        tab.close()
        server.should_exit = True


def test_v9_team_mode_shows_sign_in(browser, tmp_path):
    app, server, base = _serve(make_config(tmp_path, autostart=False, settings={"min_free_gb": 0}))
    owner = browser.new_page()
    tab = None
    try:
        enabled = owner.request.post(base + "/api/team/enable", headers=AUTH, data={"username": "riley", "password": "correct-horse-battery"})
        assert enabled.ok, enabled.text()
        owner.close()
        # From here on, treat the test browser as another computer on the network.
        app.state.team.trusted_clients = frozenset()
        tab = browser.new_page()
        errors, failed = _watch(tab)
        tab.goto(base)
        expect(tab.get_by_test_id("signin-screen")).to_be_visible(timeout=15000)
        expect(tab.locator("#app-shell")).to_be_hidden()
        tab.get_by_test_id("signin-username").fill("riley")
        tab.get_by_test_id("signin-password").fill("wrong-password-123")
        tab.get_by_test_id("signin-submit").click()
        expect(tab.get_by_test_id("signin-error")).to_be_visible(timeout=10000)
        tab.get_by_test_id("signin-password").fill("correct-horse-battery")
        tab.get_by_test_id("signin-submit").click()
        expect(tab.get_by_test_id("user-badge")).to_contain_text("riley", timeout=15000)
        expect(tab.get_by_test_id("user-badge")).to_contain_text("Admin")
        expect(tab.get_by_test_id("sign-out")).to_be_visible()
        expect(tab.get_by_test_id("stats")).to_contain_text("downloadable", timeout=15000)
        tab.get_by_test_id("sign-out").click()
        expect(tab.get_by_test_id("signin-screen")).to_be_visible(timeout=15000)
        _drop_status(errors, 401)
        assert errors == []
        assert failed == []
    finally:
        if tab:
            tab.close()
        server.should_exit = True


def test_v10_star_a_row_and_build_a_list(page):
    tab, _errors, _failed, ui = page
    items = tab.request.get(ui["base"] + "/api/items", headers=AUTH).json()["items"]
    row = next(item for item in items if item["method"] != "manual")
    tab.get_by_test_id("tab-catalog").click()
    tab.get_by_test_id("search").fill(row["src"])
    star = tab.get_by_test_id("star-" + row["id"])
    expect(star).to_have_attribute("aria-pressed", "false")
    star.click()
    expect(tab.get_by_test_id("star-" + row["id"])).to_have_attribute("aria-pressed", "true")
    tab.get_by_test_id("search").fill("")
    tab.get_by_test_id("collection-filter").select_option("favorites")
    expect(tab.locator("#item-list article.item-row")).to_have_count(1)
    tab.get_by_test_id("lists-card").locator("summary").click()
    tab.get_by_test_id("list-new-name").fill("Laptop kit")
    tab.get_by_test_id("list-new-shown").check()
    tab.get_by_test_id("list-new-save").click()
    expect(tab.get_by_test_id("list-status")).to_contain_text("Made Laptop kit with 1 row.")
    expect(tab.get_by_test_id("list-laptop-kit")).to_be_visible()
    tab.get_by_test_id("collection-filter").select_option("laptop-kit")
    expect(tab.locator("#item-list article.item-row")).to_have_count(1)
    tab.get_by_test_id("list-plan-laptop-kit").click()
    expect(tab.get_by_test_id("list-status")).to_contain_text("1 of 1 rows fit")
    tab.get_by_test_id("list-delete-laptop-kit").click()
    tab.get_by_test_id("list-delete-laptop-kit").click()
    expect(tab.get_by_test_id("list-laptop-kit")).to_have_count(0)
    expect(tab.get_by_test_id("collection-filter")).to_have_value("all")
    tab.request.delete(ui["base"] + "/api/favorites/" + row["id"], headers={**AUTH, "Origin": ui["base"]})


def test_joe_catalog_queue_delete_space_and_notices(page):
    tab, _errors, _failed, ui = page
    tab.get_by_test_id("tab-catalog").click()
    tab.get_by_test_id("section-open_weight_models").click()
    maker_buttons = tab.locator("#item-list button.section-head")
    labels = maker_buttons.all_text_contents()
    assert labels
    assert all("Show " not in label and "Hide " not in label for label in labels)
    names = [label.lstrip("▸▾ ").split(" (")[0].strip() for label in labels]
    assert names == sorted(names, key=str.casefold)
    tab.get_by_test_id("search").fill("Qwen4-35B-A3B (BF16")
    card = tab.get_by_test_id("item-s01-001")
    expect(card).to_be_visible()
    card.get_by_role("button", name="Check Latest Version & Size").click()
    expect(tab.get_by_test_id("item-feedback-s01-001")).to_be_visible(timeout=15000)
    expect(tab.get_by_test_id("item-feedback-s01-001")).not_to_contain_text("single vendor release feed")
    card.get_by_test_id("queue-s01-001").click()
    expect(tab.get_by_test_id("item-feedback-s01-001")).to_contain_text("Queued", timeout=10000)
    tab.get_by_test_id("tab-settings").click()
    expect(tab.get_by_test_id("auto-resolve-hf")).to_be_checked()
    tab.get_by_test_id("tab-catalog").click()
    tab.get_by_test_id("search").fill("")
    tab.get_by_test_id("suite-filter").select_option("3")
    banner = tab.get_by_test_id("gguf-trap")
    expect(banner).to_be_visible()
    tab.get_by_test_id("dismiss-gguf-banner").click()
    expect(banner).to_be_hidden()
    expect(tab.get_by_test_id("stats")).to_contain_text("Archive uses")
    tab.get_by_test_id("tab-queue").click()
    if tab.locator("[data-action='cancel']").count():
        tab.locator("[data-action='cancel']").first.click()
        tab.get_by_test_id("tab-catalog").click()
        tab.get_by_test_id("clear-filters").click()
        tab.get_by_test_id("search").fill("Qwen4-35B-A3B (BF16")
        expect(tab.get_by_test_id("delete-files-s01-001")).to_be_visible()
        expect(tab.get_by_test_id("space-s01-001")).to_be_visible()
