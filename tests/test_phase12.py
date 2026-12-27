"""Phase 1 and Phase 2: update, daily refresh, drill, llama-server, compliance, fit, signing docs."""

from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app.auto_refresh import AutoRefresh, most_recent_slot, parse_hhmm
from app.compliance import PACK_DIR, PACK_ZIP, export_pack
from app.drill import run_drill
from app.fit_advisor import advise_item, detect_ram_gb, fit_label
from app.installer_fetch import GUIDED_CAPTURE, check_item
from app.llama_serve import LlamaServe, find_free_port
from app.main import ROOT, create_app
from app.repo_refresh import RepoRefresh
from app.self_update import parse_sums, pick_asset
from tests.conftest import AUTH, make_config
from tests.test_smoke import _archive
from tests.test_upstream_diff import ITEM, NEW, OLD, TREES, hub


def test_daily_slot_and_catch_up_does_not_double_fire(tmp_path):
    assert parse_hhmm("03:00") == (3, 0)
    now = datetime(2026, 12, 24, 10, 0, 0)
    slot = most_recent_slot(now, 3, 0)
    assert slot == datetime(2026, 12, 24, 3, 0, 0)
    early = most_recent_slot(datetime(2026, 12, 24, 1, 0, 0), 3, 0)
    assert early == datetime(2026, 12, 23, 3, 0, 0)

    class State:
        def settings(self):
            return {"auto_refresh_enabled": True, "auto_refresh_time": "03:00"}

    class Refresh:
        def __init__(self):
            self.runs = 0

        def running(self):
            return False

        def run_now(self, download=True, confirm_space=True):
            self.runs += 1
            return {"status": "done", "message": "Checked."}

    clock = {"now": datetime(2026, 12, 24, 10, 0, 0).timestamp()}
    refresh = Refresh()
    job = AutoRefresh(refresh, State(), tmp_path, clock=lambda: clock["now"], now_local=lambda: datetime.fromtimestamp(clock["now"]))
    assert job.due() is True
    job.tick()
    assert refresh.runs == 1
    assert job.due() is False
    job.tick()
    assert refresh.runs == 1
    clock["now"] = datetime(2026, 12, 25, 3, 5, 0).timestamp()
    job.now_local = lambda: datetime.fromtimestamp(clock["now"])
    assert job.due() is True


def test_update_button_checks_archived_repos_and_queues_changes(tmp_path):
    config = make_config(tmp_path)
    config.checksum_fetch = hub(TREES)
    app = create_app(config)
    app.state.custom.add_item(dict(ITEM))
    folder = tmp_path / "nas" / "01-llms" / "small"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text("{}", encoding="utf-8")
    app.state.state.update_record("custom-hf", status="completed", resolved_revision=OLD)
    app.state.state.save()
    client = TestClient(app, headers=AUTH)
    started = client.post("/api/refresh", json={"download": True, "confirm_space": True})
    assert started.status_code == 200
    app.state.repo_refresh.wait(10)
    status = client.get("/api/refresh").json()["refresh"]
    assert status["status"] in {"done", "done_with_errors"}
    assert status["checked"] >= 1
    assert "custom-hf" in (status.get("queued") or []) or status.get("updated") >= 1
    record = app.state.state.record("custom-hf")
    assert record.get("upstream_revision") == NEW


def test_guided_cuda_capture_needs_an_nvidia_https_link():
    assert "s10-001" in GUIDED_CAPTURE and "s10-002" in GUIDED_CAPTURE
    try:
        check_item({"id": "s10-001", "method": "manual"}, {})
        raise AssertionError("expected a guided error")
    except Exception as exc:
        assert "NVIDIA" in str(exc)
    try:
        check_item({"id": "s10-001", "method": "manual"}, {"url_override": "https://example.com/cuda.exe"})
        raise AssertionError("expected an NVIDIA host error")
    except Exception as exc:
        assert "NVIDIA" in str(exc)
    assert check_item(
        {"id": "s10-001", "method": "manual"},
        {"url_override": "https://developer.download.nvidia.com/compute/cuda/cuda.exe"},
    ) == ["https://developer.download.nvidia.com/compute/cuda/cuda.exe"]


def test_airgap_drill_saves_report_and_says_what_was_not_loaded(tmp_path):
    base = _archive(tmp_path / "nas")
    data = tmp_path / "data"
    data.mkdir()
    result = run_drill(str(base), data, gguf_which=lambda name: None)
    assert result["offline"] is True
    assert result["network"] == "not used"
    assert (data / "drill-report.json").is_file()
    assert (data / "drill-checklist.txt").is_file()
    names = [check["name"] for check in result["smoke"]["checks"]]
    assert "gguf_run" in names
    assert result["ok"] and result["untested"] == 1
    assert any(line.startswith("NOT TESTED") for line in result["summary"])
    assert "NOT TESTED" in (data / "drill-checklist.txt").read_text(encoding="utf-8")


def test_llama_server_start_health_and_stop(tmp_path):
    folder = tmp_path / "model"
    folder.mkdir()
    gguf = folder / "tiny.gguf"
    gguf.write_bytes(b"GGUF" + b"\0" * 8)

    class FakeProc:
        def __init__(self):
            self.pid = 42
            self._code = None

        def poll(self):
            return self._code

        def terminate(self):
            self._code = 0

        def kill(self):
            self._code = -9

        def wait(self, timeout=None):
            return self._code

    class FakeRuntimes:
        def _locate(self, item, file):
            return gguf, {"projectors": [], "folder": str(folder)}

    serve = LlamaServe(
        FakeRuntimes(),
        which=lambda name: "/usr/bin/llama-server" if "llama-server" in name else None,
        popen=lambda *args, **kwargs: FakeProc(),
        health=lambda url, timeout=2.0: True,
        sleep=lambda seconds: None,
    )
    started = serve.start({"id": "s01-001"}, "tiny.gguf")
    assert started["status"] == "running"
    assert started["url"].startswith("http://127.0.0.1:")
    stopped = serve.stop()
    assert stopped["status"] == "stopped"
    assert 8080 <= find_free_port() <= 8099


def test_compliance_pack_and_hardware_fit(tmp_path):
    base = tmp_path / "nas"
    base.mkdir()
    (base / "ARCHIVE-MANIFEST.json").write_text('{"items": []}', encoding="utf-8")
    data = tmp_path / "data"
    data.mkdir()
    pack = export_pack(str(base), data, [], {})
    assert pack["ok"] is True
    assert (base / PACK_DIR / "LICENSES.csv").is_file()
    assert (base / PACK_ZIP).is_file()
    assert fit_label(4, 16) == "comfortable"
    assert fit_label(12, 16) == "tight"
    assert fit_label(20, 16) == "too large"
    item = {"id": "m", "name": "Tiny 1B Q4_K_M GGUF", "category": "open_weight_model", "gb": 1, "include": ["*.gguf"]}
    row = advise_item(item, {}, 16, 8, 100)
    assert row["fit"] in {"comfortable", "tight", "too large", "unknown"}
    assert detect_ram_gb() is None or detect_ram_gb() > 0


def test_verified_app_update_download(tmp_path):
    payload = b"wheel-bytes"
    digest = __import__("hashlib").sha256(payload).hexdigest()
    sums = f"{digest}  offline_ai_archive-99.0.0-py3-none-any.whl\n"

    def fetch(url):
        return [{
            "tag_name": "v99.0.0",
            "draft": False,
            "prerelease": False,
            "html_url": "https://github.com/owner/app/releases/tag/v99.0.0",
            "assets": [
                {"name": "SHA256SUMS.txt", "browser_download_url": "https://github.com/owner/app/releases/download/v99.0.0/SHA256SUMS.txt", "size": len(sums)},
                {"name": "offline_ai_archive-99.0.0-py3-none-any.whl", "browser_download_url": "https://github.com/owner/app/releases/download/v99.0.0/offline_ai_archive-99.0.0-py3-none-any.whl", "size": len(payload)},
            ],
        }]

    def download(url, dest, cancel=None):
        dest.parent.mkdir(parents=True, exist_ok=True)
        data = sums.encode() if url.endswith("SHA256SUMS.txt") else payload
        dest.write_bytes(data)
        return __import__("hashlib").sha256(data).hexdigest(), len(data)

    from app.self_update import SelfUpdate

    updater = SelfUpdate(tmp_path, lambda: "owner/app", fetch=fetch, download=download)
    result = updater.download()
    assert result["verified"] is True
    assert Path(result["download_path"]).read_bytes() == payload
    assert parse_sums(sums)["offline_ai_archive-99.0.0-py3-none-any.whl"] == digest
    assert pick_asset([{"name": "offline_ai_archive-99.0.0-py3-none-any.whl"}], platform="linux")["name"].endswith(".whl")


def test_routes_and_cli_parser(tmp_path):
    app = create_app(make_config(tmp_path))
    client = TestClient(app, headers=AUTH)
    assert client.get("/api/hardware").status_code == 200
    assert client.get("/api/refresh").status_code == 200
    assert client.get("/api/runtimes/server").json()["status"] == "stopped"
    assert client.post("/api/settings", json={"auto_refresh_time": "25:00"}, headers=AUTH).status_code == 400
    assert client.post("/api/settings", json={"auto_refresh_enabled": True, "auto_refresh_time": "04:30"}, headers=AUTH).status_code == 200
    from app.cli import build_parser

    args = build_parser().parse_args(["drill", "--archive", "/a", "--offline"])
    assert args.command == "drill" and args.offline
    args = build_parser().parse_args(["update", "--archive", "/a", "--check-only"])
    assert args.command == "update" and args.check_only
    text = (ROOT / "docs" / "AIRGAP-DRILL.md").read_text(encoding="utf-8")
    assert "drill --archive" in text
    assert "\u2014" not in text and "\u2013" not in text


def test_refresh_job_class_exists():
    assert RepoRefresh.name == "repo-refresh"
