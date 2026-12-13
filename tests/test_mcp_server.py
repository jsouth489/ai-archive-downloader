"""Feature: an MCP server that agents can ask about the archive."""

import io
import json
import subprocess
import sys

from app.main import ROOT
from app.mcp_server import TOOLS, ArchiveReader, handle, serve
from tests.conftest import CATALOG


def _reader(tmp_path):
    archive = tmp_path / "archive"
    (archive / "01-llms" / "Qwen4-35B-A3B").mkdir(parents=True)
    state = {"items": {"s01-001": {"status": "completed", "checksum_status": "verified", "resolved_revision": "a" * 40}}}
    (archive / "_archive_state.json").write_text(json.dumps(state))
    custom = {"items": [{"id": "custom-x", "name": "My extra", "method": "http", "license": "MIT", "src": "https://e.example/x.ckpt", "download_url": "https://e.example/x.ckpt", "relpath": "10/x.ckpt"}]}
    (archive / "custom_items.json").write_text(json.dumps(custom))
    return ArchiveReader(str(archive), CATALOG, tmp_path / "data")


def _call(reader, name, arguments=None, msg_id=1):
    return handle(reader, {"jsonrpc": "2.0", "id": msg_id, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}})


def test_initialize_and_list_tools(tmp_path):
    reader = _reader(tmp_path)
    init = handle(reader, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
    assert init["result"]["protocolVersion"] == "2025-06-18" and "tools" in init["result"]["capabilities"]
    assert handle(reader, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    names = [tool["name"] for tool in handle(reader, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]]
    assert names == ["archive_summary", "list_items", "get_item", "queue_items", "plan_archive", "check_policy", "pickle_scan_status", "verify_archive_proof"]
    writers = [tool["name"] for tool in TOOLS if not tool["annotations"]["readOnlyHint"]]
    assert writers == ["queue_items"]
    assert handle(reader, {"jsonrpc": "2.0", "id": 3, "method": "resources/write"})["error"]["code"] == -32601


def test_tools_answer_from_the_archive(tmp_path):
    reader = _reader(tmp_path)
    summary = _call(reader, "archive_summary")["result"]["structuredContent"]
    assert summary["by_status"]["completed"] == 1 and summary["manifest_signature"] == "no_manifest"
    listed = _call(reader, "list_items", {"status": "completed"})["result"]["structuredContent"]
    assert [row["id"] for row in listed["items"]] == ["s01-001"]
    found = _call(reader, "list_items", {"query": "my extra"})["result"]["structuredContent"]
    assert found["items"][0]["safety"] == ["pickle"]
    item = _call(reader, "get_item", {"id": "s01-001"})["result"]["structuredContent"]
    assert item["present_on_disk"] and item["checksum_status"] == "verified" and item["archived_revision"] == "a" * 40
    missing = _call(reader, "get_item", {"id": "nope"})["result"]
    assert missing["isError"] and "list_items" in missing["structuredContent"]["error"]
    assert _call(reader, "delete_item", {"id": "s01-001"})["error"]["code"] == -32602


def test_stdio_loop_and_bad_json(tmp_path):
    reader = _reader(tmp_path)
    stdin = io.StringIO('not json\n\n{"jsonrpc":"2.0","id":7,"method":"ping"}\n')
    stdout = io.StringIO()
    serve(reader, stdin, stdout)
    lines = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert lines[0]["error"]["code"] == -32700 and lines[1] == {"jsonrpc": "2.0", "id": 7, "result": {}}


def test_runs_as_a_module(tmp_path):
    reader = _reader(tmp_path)
    request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "archive_summary", "arguments": {}}})
    done = subprocess.run(
        [sys.executable, "-m", "app.mcp_server", "--archive", reader.archive, "--catalog", str(CATALOG), "--data-dir", str(tmp_path / "data")],
        input=request + "\n", capture_output=True, text=True, cwd=ROOT, timeout=60, check=False,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["result"]["structuredContent"]["items_total"] > 100


def test_read_only_plan_policy_scan_and_proof_tools(tmp_path):
    reader = _reader(tmp_path)
    state = json.loads((tmp_path / "archive" / "_archive_state.json").read_text())
    state["settings"] = {"policy": {"block_pickle": True}}
    state["items"]["custom-x"] = {"status": "completed", "pickle_scan": "dangerous", "pickle_scan_detail": "imports os.system"}
    (tmp_path / "archive" / "_archive_state.json").write_text(json.dumps(state))
    planned = _call(reader, "plan_archive", {"drive_gb": 2000, "vram_gb": 24, "ram_gb": 64})["result"]
    assert not planned["isError"] and planned["structuredContent"]["items"] and "Only a plan" in planned["structuredContent"]["note"]
    bad = _call(reader, "plan_archive", {"drive_gb": 0})["result"]
    assert bad["isError"]
    policy = _call(reader, "check_policy", {"item_ids": ["custom-x", "s01-001", "nope"]})["result"]["structuredContent"]
    assert "custom-x" in [row["id"] for row in policy["blocked"]] and policy["unknown_ids"] == ["nope"]
    scans = _call(reader, "pickle_scan_status")["result"]["structuredContent"]
    assert scans["verdict"] == "dangerous" and scans["counts"]["dangerous"] == 1
    proof = _call(reader, "verify_archive_proof")["result"]["structuredContent"]
    assert proof["trusted"] is False and proof["manifest"]["status"] == "no_manifest"


def test_installed_copy_finds_the_per_user_data_folder(tmp_path, monkeypatch):
    from app import mcp_server

    data = tmp_path / "userdata"
    data.mkdir()
    (data / "user_config.json").write_text(json.dumps({"base_dir": str(tmp_path / "archive")}))
    monkeypatch.setattr(mcp_server, "default_data_dir", lambda: data)
    seen = {}
    monkeypatch.setattr(mcp_server, "serve", lambda reader: seen.update(reader=reader))
    assert mcp_server.main([]) == 0
    assert seen["reader"].data_dir == data and seen["reader"].archive == str(tmp_path / "archive")
    assert seen["reader"].catalog_path.is_file()
