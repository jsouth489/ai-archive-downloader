"""Version 4: checksum retry, pinned revisions, air-gapped manifest, alerts, batch import."""

import hashlib
import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.commands import display_command
from app.downloaders import DownloadSpec, RealDownloader, RecordingRunner, build_spec, docker_pull_ref, hf_argv
from app.main import ROOT, create_app
from app.manifest import export_manifest, verify_manifest
from app.notifications import _is_shutdown, desktop_argv, shutdown_argv
from app.revisions import resolve_local_revision
from tests.conftest import AUTH, git_args, make_config
from tests.hub import Hub

STUB = b"offline-ai-archive\n"
STUB_SHA = hashlib.sha256(STUB).hexdigest()
BAD = "ab" * 32
PIN = "a" * 40
UPSTREAM = "b" * 40


def _http_item():
    return {
        "id": "custom-checksum",
        "name": "Checksum payload",
        "suite": 10,
        "tier": "opt",
        "kind": "web",
        "method": "http",
        "src": "https://github.com/acme/tool/releases/download/v1/payload.bin",
        "license": "Unknown",
        "gb": 0.001,
        "size_bytes_est": len(STUB),
        "note": "checksum test",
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


def _release_fetch(digest):
    def fetch(url, token=None):
        return {"assets": [{"name": "payload.bin", "size": len(STUB), "digest": "sha256:" + digest}]}

    return fetch


def test_checksum_mismatch_retries_then_fails(tmp_path, clock, disk):
    app = create_app(
        make_config(
            tmp_path,
            clock=clock,
            disk=disk,
            fake_polls=1,
            checksum_fetch=_release_fetch(BAD),
            settings={"checksum_max_retries": 1, "max_concurrent": 1, "auto_verify_checksums": True},
        )
    )
    calls = []
    app.state.notifications.runner = lambda argv: calls.append(list(argv)) or 0
    app.state.custom.add_item(_http_item())
    queue = app.state.queue
    queue.enqueue(["custom-checksum"], confirm_space=True)
    for _ in range(8):
        queue.tick()
        record = queue.state.record("custom-checksum")
        if record.get("status") == "failed" and record.get("checksum_status") == "mismatch":
            break
    record = queue.state.record("custom-checksum")
    assert record["status"] == "failed"
    assert record["checksum_status"] == "mismatch"
    assert record["checksum_retries"] == 1
    assert len(record["checksum_mismatch_history"]) == 2
    assert BAD in record["error"]
    assert STUB_SHA in record["error"]
    assert any(BAD in line and STUB_SHA in line for line in queue.logs("custom-checksum"))
    assert any(event["event"] == "item_failed" for event in app.state.notifications.events)
    clock.advance(seconds=500)
    queue.tick()
    assert queue.state.record("custom-checksum")["status"] == "failed"


def test_matching_checksum_completes_and_can_be_disabled(tmp_path, clock, disk):
    app = create_app(
        make_config(
            tmp_path,
            clock=clock,
            disk=disk,
            fake_polls=1,
            checksum_fetch=_release_fetch(STUB_SHA),
            settings={"auto_verify_checksums": True, "max_concurrent": 1},
        )
    )
    app.state.custom.add_item(_http_item())
    queue = app.state.queue
    queue.enqueue(["custom-checksum"], confirm_space=True)
    queue.tick()
    queue.tick()
    record = queue.state.record("custom-checksum")
    assert record["status"] == "completed"
    assert record["checksum_status"] == "verified"
    assert any("Upstream checksum verified." in line for line in queue.logs("custom-checksum"))

    other = dict(_http_item(), id="custom-skip", relpath="10-glue/custom/skip/payload.bin")
    app.state.queue.update_settings({"auto_verify_checksums": False})
    app.state.custom.add_item(other)
    queue.enqueue(["custom-skip"], confirm_space=True)
    queue.tick()
    queue.tick()
    skipped = queue.state.record("custom-skip")
    assert skipped["status"] == "completed"
    assert not skipped.get("checksum_status")


def test_pinned_revision_is_passed_to_hf_and_not_overwritten(tmp_path, clock, disk):
    resolved = "c" * 40
    seen = []

    def fetch(url, token=None):
        return {"sha": resolved, "oid": resolved}

    def fake_snapshot(**kwargs):
        seen.append(kwargs)
        dest = Path(kwargs["local_dir"])
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "README.txt").write_text("pinned\n", encoding="utf-8")
        return str(dest)

    app = create_app(make_config(tmp_path, clock=clock, disk=disk, checksum_fetch=fetch, settings={"auto_verify_checksums": True}))
    app.state.queue.downloader = RealDownloader(hf_snapshot=fake_snapshot)
    item = next(row for row in app.state.catalog.items.values() if row["method"] == "hf_snapshot")
    app.state.state.update_record(item["id"], pinned_revision=PIN)
    app.state.state.save()
    queue = app.state.queue
    queue.enqueue([item["id"]], confirm_space=True)
    for _ in range(20):
        queue.tick()
        if queue.state.record(item["id"])["status"] in {"completed", "failed"}:
            break
    assert seen and seen[0]["revision"] == PIN
    record = queue.state.record(item["id"])
    assert record["status"] == "completed"
    assert record["pinned_revision"] == PIN
    assert record["resolved_revision"] == resolved
    spec = build_spec({**item, "pinned_revision": PIN}, str(tmp_path), {})
    assert hf_argv(spec)[-2:] == ["--local-dir", spec.dest]
    command = display_command({**item, "pinned_revision": PIN, "source_command": None}, str(tmp_path))
    assert f"--revision {PIN}" in command


def test_pin_unpin_and_drift_do_not_overwrite_the_archive_sha(tmp_path, clock, disk):
    def fetch(url, token=None):
        if "commits" in url or "/api/models/" in url or "hub.docker.com" in url:
            return {"sha": UPSTREAM, "oid": UPSTREAM, "digest": "sha256:" + UPSTREAM}
        return []

    app = create_app(make_config(tmp_path, clock=clock, disk=disk, checksum_fetch=fetch))
    item = next(row for row in app.state.catalog.items.values() if row["src"] == "Qwen/Qwen4-35B-A3B")
    with TestClient(app, headers=AUTH) as client:
        missing = client.post(f"/api/items/{item['id']}/pin-revision", json={"pinned": True, "revision": "nope"})
        assert missing.status_code == 400
        pinned = client.post(f"/api/items/{item['id']}/pin-revision", json={"pinned": True, "revision": PIN})
        assert pinned.status_code == 200
        assert pinned.json()["pinned_revision"] == PIN
        drift = client.post("/api/revisions/check-drift", json={"item_ids": [item["id"]]})
        assert drift.status_code == 200
        row = drift.json()["items"][0]
        assert row["drift"] is True
        assert row["message"] == "Upstream moved."
        assert row["upstream_revision"] == UPSTREAM
        assert row["pinned_revision"] == PIN
        again = client.get("/api/items", params={"q": "Qwen4-35B-A3B (BF16"})
        saved = again.json()["items"][0]
        assert saved["pinned_revision"] == PIN
        assert saved["resolved_revision"] == ""
        assert saved["drift"] is True
        assert saved["upstream_revision"] == UPSTREAM
        cleared = client.post(f"/api/items/{item['id']}/pin-revision", json={"pinned": False})
        assert cleared.json()["pinned_revision"] == ""
        same = client.post("/api/revisions/check-drift", json={"item_ids": [item["id"]]})
        assert same.json()["items"][0]["drift"] is False


def test_git_checkout_and_docker_digest_stay_single_process(tmp_path):
    runner = RecordingRunner()
    spec = DownloadSpec(
        item_id="git-pin",
        method="git",
        dest=str(tmp_path / "repo"),
        is_file=False,
        label="tool",
        git_url="https://github.com/acme/tool.git",
        revision=PIN,
    )
    from app.downloaders import GitCheckoutHandle

    handle = GitCheckoutHandle(spec, runner, {})
    assert handle.poll().finished is False
    assert handle.poll().finished is True
    assert runner.calls[0]["argv"][:2] == ["git", "clone"]
    assert git_args(runner.calls[1]["argv"])[:3] == ["git", "-C", spec.dest]
    assert runner.calls[1]["argv"][-1] == PIN
    image = DownloadSpec(item_id="d", method="docker", dest="/tmp/img.tar", is_file=True, label="img", docker_image="org/name:latest", revision="sha256:" + BAD)
    assert docker_pull_ref(image) == "org/name@sha256:" + BAD


def test_manifest_export_and_offline_verify(tmp_path, clock, disk, monkeypatch):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk))
    item = next(row for row in app.state.catalog.items.values() if row.get("src") == "Qwen/Qwen4-35B-A3B" and row.get("method") == "hf_snapshot")
    folder = Path(app.state.state.base_dir) / "01-llms" / "Qwen4-35B-A3B"
    folder.mkdir(parents=True)
    target = folder / "weights.bin"
    target.write_bytes(b"qwen-weights")
    app.state.state.update_record(item["id"], status="completed", pinned_revision=PIN, resolved_revision=UPSTREAM)
    with TestClient(app, headers=AUTH) as client:
        exported = client.post("/api/manifest/export")
        assert exported.status_code == 200
        body = exported.json()
        assert body["format"] == "offline-ai-archive-manifest-v5"
        assert body["offline"] is True
        assert any(row["id"] == item["id"] and row["pinned_revision"] == PIN for row in body["items"])
        listed = next(row for row in body["items"] if row["id"] == item["id"])
        assert listed["files"][0]["sha256"] == hashlib.sha256(b"qwen-weights").hexdigest()
        assert "hf download" in listed["restore_command"]
        assert PIN in listed["restore_command"] or UPSTREAM in listed["restore_command"]
        assert (Path(app.state.state.base_dir) / "ARCHIVE-MANIFEST.json").is_file()
        assert (Path(app.state.state.base_dir) / "SHA256SUMS").is_file()

        def boom(*args, **kwargs):
            raise AssertionError("offline verify tried to use the network")

        monkeypatch.setattr("urllib.request.urlopen", boom)
        verified = client.post("/api/manifest/verify")
        assert verified.status_code == 200
        assert verified.json()["ok"] is True
        assert verified.json()["passed"] >= 1
        target.write_bytes(b"tampered")
        mismatch = client.post("/api/manifest/verify")
        assert mismatch.json()["ok"] is False
        assert mismatch.json()["mismatch"] >= 1
        target.unlink()
        missing = client.post("/api/manifest/verify")
        assert missing.json()["missing"] >= 1
        direct = verify_manifest(app.state.state.base_dir)
        assert direct["missing"] >= 1
        empty = export_manifest(app.state.state.base_dir, [], {})
        assert empty["item_count"] == 0


def test_notifications_webhook_and_armed_hook(tmp_path, clock, disk):
    config = make_config(tmp_path, clock=clock, disk=disk, fake_polls=1, settings={"auto_verify_checksums": False, "min_free_gb": 20})
    config.user_config_path.write_text('{"allow_post_queue_command": true}', encoding="utf-8")
    app = create_app(config)
    calls = []
    posts = []
    app.state.notifications.runner = lambda argv: calls.append(list(argv)) or 0
    app.state.notifications.poster = lambda url, payload: posts.append((url, payload)) or 204
    with TestClient(app, headers=AUTH) as client:
        saved = client.post(
            "/api/settings",
            json={
                "desktop_notifications": True,
                "webhook_url": "https://example.test/hook",
                "post_queue_hook": "custom_command",
                "post_queue_command": "printf v4",
                "post_queue_command_enabled": False,
                "shutdown_armed": False,
            },
        )
        assert saved.status_code == 200
        note = client.post("/api/notifications/test")
        assert note.status_code == 200
        assert "Desktop" in note.json()["summary"] or "Webhook" in note.json()["summary"]
        assert posts and posts[-1][0] == "https://example.test/hook"
        assert posts[-1][1]["event"] == "test"
        assert not any(argv[:1] == ["printf"] for argv in calls)
        bad = client.post("/api/settings", json={"webhook_url": "file:///tmp/x"})
        assert bad.status_code == 400
        bad_hook = client.post("/api/settings", json={"post_queue_hook": "rm-rf"})
        assert bad_hook.status_code == 400

    item = next(row for row in app.state.catalog.items.values() if row["name"] == "AnyJev (serving code)")
    queue = app.state.queue
    queue.enqueue([item["id"]])
    queue.tick()
    queue.tick()
    assert queue.state.record(item["id"])["status"] == "completed"
    assert not any(argv and argv[0] == "printf" for argv in calls)
    queue.update_settings({"post_queue_command_enabled": True})
    other = next(row for row in app.state.catalog.items.values() if row["name"] == "CLM (serving code)")
    queue.enqueue([other["id"]])
    queue.tick()
    queue.tick()
    assert ["printf", "v4"] in calls
    calls.clear()
    queue.update_settings({"post_queue_hook": "shutdown_when_done", "shutdown_armed": False, "post_queue_command_enabled": False})
    third = next(row for row in app.state.catalog.items.values() if row["name"] == "jevos (CPU decider)")
    queue.enqueue([third["id"]])
    queue.tick()
    queue.tick()
    assert not any(_is_shutdown(argv) for argv in calls)
    queue.update_settings({"shutdown_armed": True})
    fourth = next(row for row in app.state.catalog.items.values() if row["name"] == "jev-decision-head (head weights and patches)")
    queue.enqueue([fourth["id"]])
    queue.tick()
    queue.tick()
    # shutdown on Windows and Linux, osascript "shut down" on macOS
    assert any(_is_shutdown(argv) for argv in calls)


def test_disk_hold_notifies_once(tmp_path, clock):
    from app.disk import MutableDisk

    probe = MutableDisk(10**18)
    app = create_app(make_config(tmp_path, clock=clock, disk=probe, fake_polls=30, settings={"min_free_gb": 20, "max_concurrent": 1}))
    events = []
    app.state.notifications.runner = lambda argv: 0
    original = app.state.notifications.dispatch

    def spy(settings, event, detail=None, run_hook=None):
        events.append(event)
        return original(settings, event, detail, run_hook=run_hook)

    app.state.notifications.dispatch = spy
    item = next(row for row in app.state.catalog.items.values() if row["name"] == "AnyJev (serving code)")
    queue = app.state.queue
    queue.enqueue([item["id"]])
    queue.tick()
    probe.free = 0
    queue.tick()
    queue.tick()
    assert events.count("disk_hold") == 1
    assert queue.disk_hold is True


def test_batch_import_classifies_lines(tmp_path, clock, disk):
    hub = Hub()
    try:
        app = create_app(
            make_config(
                tmp_path,
                clock=clock,
                disk=disk,
                hf_api_base=hub.origin,
                github_api_base=hub.origin,
                settings={"min_free_gb": 0},
            )
        )
        text = "acme/demo-gguf\nnot a repo\nacme/demo-gguf\nhttps://github.com/acme/tool\nQwen/Qwen4-35B-A3B\n"
        with TestClient(app, headers=AUTH) as client:
            inspected = client.post("/api/custom/batch-inspect", json={"text": text})
            assert inspected.status_code == 200
            rows = inspected.json()["lines"]
            assert [row["status"] for row in rows] == ["valid", "invalid", "duplicate", "valid", "duplicate"]
            saved = client.post(
                "/api/custom/batch",
                json={"text": text, "suite": 1, "tier": "opt", "category": "open_weight_model", "queue": True},
            )
            assert saved.status_code == 200
            body = saved.json()
            assert len(body["saved"]) == 2
            assert body["queued"]["queued"]
            names = {item["name"] for item in client.get("/api/custom").json()["items"]}
            assert "Demo GGUF" in names
            assert "tool" in names
    finally:
        hub.close()


def test_readme_matches_catalog_count_and_assets_are_versioned():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    catalog = json.loads((ROOT / "data" / "catalog.json").read_text(encoding="utf-8"))
    assert "289-item" in readme
    assert catalog["item_count"] == 289
    assert "ARCHIVE-MANIFEST" in readme
    assert "Auto-verify upstream checksums" in readme
    assert "Batch Import" in readme
    assert "\u2014" not in readme and "\u2013" not in readme
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert "styles.css?v=17" in html
    assert "app.js?v=17" in html
    assert "?v=8" not in html
    assert "?v=7" not in html
    assert "?v=6" not in html
    assert "?v=5" not in html
    assert "?v=4" not in html
    assert "?v=3" not in html
    script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert "\u2014" not in script and "\u2013" not in script


def test_static_cache_is_not_stored(client):
    response = client.get("/static/app.js?v=17")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"


def test_desktop_commands_are_headless_safe(monkeypatch):
    monkeypatch.setattr("app.notifications.sys.platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert desktop_argv("Title", "Body") is None
    monkeypatch.setenv("DISPLAY", ":1")
    argv = desktop_argv("Title", "Queue completed")
    assert argv[0] == "notify-send"
    monkeypatch.setattr("app.notifications.sys.platform", "darwin")
    osa = desktop_argv("Hello", "Done")
    assert osa[0] == "osascript"
    assert "display notification" in osa[2]
    monkeypatch.setattr("app.notifications.sys.platform", "win32")
    toast = desktop_argv("Hello", "Done")
    assert toast[0] == "powershell"
    assert shutdown_argv()


def test_local_git_revision_roundtrip(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.txt").write_text("hello\n", encoding="utf-8")
    import subprocess

    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "archive@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Archive"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "README.txt"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "archive"], cwd=repo, check=True, capture_output=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    found = resolve_local_revision({"method": "git", "relpath": "repo"}, str(tmp_path), None, None)
    assert found["sha"] == head
    assert found["source"] == "git"
