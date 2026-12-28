"""Feature: a second, independent check with hf cache verify."""

import subprocess

from app.main import create_app
from app.second_opinion import classify, disagrees, run_second_opinion, verify_argv
from tests.conftest import make_config
from tests.test_v4 import STUB_SHA, _http_item, _release_fetch

HF_ITEM = {"id": "hf-one", "method": "hf_snapshot", "src": "acme/model", "relpath": "01-llms/model"}


class Runner:
    def __init__(self, code=0, output="", error=None):
        self.code, self.output, self.error = code, output, error
        self.calls = []

    def run(self, argv, env, timeout):
        self.calls.append((argv, env))
        if self.error:
            raise self.error
        return self.code, self.output


def test_argv_uses_local_dir_and_revision(tmp_path):
    argv = verify_argv({**HF_ITEM, "resolved_revision": "c" * 40}, str(tmp_path))
    assert argv[:4] == ["hf", "cache", "verify", "acme/model"]
    assert "--local-dir" in argv and argv[argv.index("--revision") + 1] == "c" * 40
    found = verify_argv(HF_ITEM, str(tmp_path), binary="/opt/venv/bin/hf")
    assert found[0] == "/opt/venv/bin/hf"


def test_token_goes_in_the_environment_not_the_command(tmp_path):
    (tmp_path / "01-llms" / "model").mkdir(parents=True)
    runner = Runner(0, "All good")
    result = run_second_opinion(HF_ITEM, str(tmp_path), "hf_secret", runner)
    argv, env = runner.calls[0]
    assert result["status"] == "ok"
    assert "hf_secret" not in " ".join(argv)
    assert env["HF_TOKEN"] == "hf_secret"


def test_outcomes(tmp_path):
    assert run_second_opinion({**HF_ITEM, "method": "http"}, str(tmp_path), None, Runner()) is None
    assert run_second_opinion(HF_ITEM, str(tmp_path), None, Runner())["status"] == "skipped"
    (tmp_path / "01-llms" / "model").mkdir(parents=True)
    assert run_second_opinion(HF_ITEM, str(tmp_path), None, Runner(error=FileNotFoundError()))["status"] == "unavailable"
    assert run_second_opinion(HF_ITEM, str(tmp_path), None, Runner(error=subprocess.TimeoutExpired("hf", 1)))["status"] == "error"
    assert run_second_opinion(HF_ITEM, str(tmp_path), None, Runner(2, "Error: No such command 'verify'."))["status"] == "unavailable"
    bad = run_second_opinion(HF_ITEM, str(tmp_path), None, Runner(1, "model.safetensors: checksum mismatch"))
    assert bad["status"] == "mismatch" and "model.safetensors" in bad["detail"]
    assert run_second_opinion({**HF_ITEM, "src": "-evil/x"}, str(tmp_path), None, Runner())["status"] == "error"


def test_classify_and_disagree():
    assert classify(0, "") == "ok"
    assert classify(1, "something else broke") == "error"
    assert disagrees("verified", "mismatch") and disagrees("mismatch", "ok")
    assert not disagrees("verified", "ok") and not disagrees("unverified", "mismatch")


def _app(tmp_path, clock, disk, opinion, **settings):
    app = create_app(
        make_config(
            tmp_path,
            clock=clock,
            disk=disk,
            fake_polls=1,
            checksum_fetch=_release_fetch(STUB_SHA),
            second_opinion=opinion,
            settings={"checksum_max_retries": 1, "max_concurrent": 1, "auto_verify_checksums": True, **settings},
        )
    )
    app.state.custom.add_item(_http_item())
    return app


def _run(app):
    queue = app.state.queue
    queue.enqueue(["custom-checksum"], confirm_space=True)
    for _ in range(10):
        queue.tick()
    return queue.state.record("custom-checksum")


def test_disagreement_retries_then_blocks_completion(tmp_path, clock, disk):
    calls = []

    def opinion(item, base_dir, token):
        calls.append(item["id"])
        return {"status": "mismatch", "detail": "payload.bin differs"}

    app = _app(tmp_path, clock, disk, opinion)
    record = _run(app)
    # One retry (checksum_max_retries is 1), then the item fails instead of completing.
    assert calls == ["custom-checksum", "custom-checksum"]
    assert record["status"] == "failed"
    assert record["checksum_status"] == "disagreement"
    assert record["second_opinion"] == "mismatch"
    assert "disagrees" in record["error"]
    events = [event["event"] for event in app.state.notifications.events]
    assert "check_warning" in events and "item_failed" in events
    snapshot = app.state.queue.snapshot()
    assert snapshot["item_status"]["custom-checksum"]["second_opinion"] == "mismatch"
    # The file the primary check matched is still on disk.
    assert any(path.is_file() for path in tmp_path.rglob("*") if path.name != "_archive_state.json")


def test_agreeing_second_check_completes(tmp_path, clock, disk):
    app = _app(tmp_path, clock, disk, lambda item, base, token: {"status": "ok", "detail": ""})
    record = _run(app)
    assert record["status"] == "completed" and record["checksum_status"] == "verified"


def test_missing_hf_binary_does_not_fail_the_item(tmp_path, clock, disk):
    app = _app(tmp_path, clock, disk, lambda item, base, token: {"status": "unavailable", "detail": "hf not found"})
    record = _run(app)
    assert record["status"] == "completed" and record["second_opinion"] == "unavailable"


def test_setting_off_skips_the_second_check(tmp_path, clock, disk):
    calls = []
    app = _app(tmp_path, clock, disk, lambda item, base, token: calls.append(1), second_opinion_verify=False)
    record = _run(app)
    assert calls == [] and record["status"] == "completed" and not record.get("second_opinion")


def test_fake_downloads_never_run_hf(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk))
    assert app.state.queue.second_opinion is None
