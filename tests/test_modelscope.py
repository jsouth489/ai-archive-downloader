"""P2-4: ModelScope repos as a download source, with a sha256 check on every file."""

import hashlib
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.checksums import upstream_files
from app.custom_items import batch_identity, build_custom_item
from app.downloaders import Control, DownloadSpec, Progress, build_spec
from app.main import create_app
from app.metadata import MetadataError, MetadataService, parse_repo_input
from app.sources import modelscope
from app.sources.multifile import MultiFileHandle
from app.throttle import RateLimiter
from tests.conftest import AUTH, CATALOG, FakeClock, make_config

API = "https://modelscope.cn/api/v1/models/qwen/tiny"
FILES = {"config.json": b'{"a": 1}\n', "model.safetensors": b"weights" * 100}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _listing(files=FILES, extra=None):
    rows = [{"Name": Path(path).name, "Path": path, "Size": len(data), "Sha256": _sha(data), "Type": "blob"} for path, data in files.items()]
    rows.append({"Name": "sub", "Path": "sub", "Type": "tree"})
    rows.extend(extra or [])
    return {"Code": 200, "Data": {"Files": rows}}


def _routes(listing=None):
    return {
        API: {"Code": 200, "Data": {"Name": "tiny", "Path": "qwen", "License": "apache-2.0", "StorageSize": 1}},
        modelscope.files_url("qwen/tiny"): listing or _listing(),
    }


def _service(routes, seen):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        key = str(request.url)
        if key not in routes:
            return httpx.Response(404, json={"Code": 404})
        return httpx.Response(200, json=routes[key])

    return MetadataService("https://hf.test", "https://gh.test", lambda: "hf-secret-token", httpx.Client(transport=httpx.MockTransport(handler)))


def _fetcher(content: dict[str, bytes], calls: list):
    def fetch(spec, limiter, control, progress):
        calls.append(spec.url)
        name = spec.url.split("FilePath=")[-1].replace("%2F", "/")
        Path(spec.dest).parent.mkdir(parents=True, exist_ok=True)
        Path(spec.dest).write_bytes(content[name])
        progress.bytes_done = len(content[name])
        progress.finished = True

    return fetch


def _spec(tmp_path, include=None):
    return DownloadSpec(item_id="ms", method="modelscope", dest=str(tmp_path / "ms"), is_file=False, label="tiny", repo_id="qwen/tiny", include=include or [])


def _run(spec, resolve, fetcher):
    handle = MultiFileHandle(spec, RateLimiter(FakeClock()), resolve, fetcher=fetcher)
    handle.join(10)
    return handle.poll()


def test_modelscope_inputs_parse():
    for text in ("https://modelscope.cn/models/qwen/tiny", "https://www.modelscope.cn/models/qwen/tiny/files", "modelscope:qwen/tiny"):
        parsed = parse_repo_input(text)
        assert (parsed.kind, parsed.src) == ("modelscope", "qwen/tiny")
        assert batch_identity(parsed) == ("modelscope", "qwen/tiny", [])
    with pytest.raises(MetadataError):
        parse_repo_input("https://modelscope.cn/models/qwen")
    with pytest.raises(MetadataError):
        parse_repo_input("modelscope:qwen/../x")


def test_inspect_lists_files_and_never_sends_the_hugging_face_token():
    seen = []
    result = _service(_routes(), seen).inspect("modelscope:qwen/tiny")
    assert result["method"] == "modelscope" and result["license"] == "apache-2.0"
    assert {row["path"] for row in result["files"]} == set(FILES)
    assert result["snapshot_bytes"] == sum(len(data) for data in FILES.values())
    assert result["suggested_category"] == "open_weight_model"
    assert seen and all("authorization" not in {key.lower() for key in request.headers} for request in seen)


def test_download_checks_every_sha256_and_a_retry_skips_finished_files(tmp_path):
    calls = []
    resolve = modelscope.resolver(lambda url, headers=None: _listing())
    progress = _run(_spec(tmp_path), resolve, _fetcher(FILES, calls))
    assert progress.finished and not progress.failed, progress.error
    for path, data in FILES.items():
        assert (tmp_path / "ms" / path).read_bytes() == data
    assert all("Revision=master" in url and url.startswith("https://modelscope.cn/") for url in calls)
    calls.clear()
    again = _run(_spec(tmp_path), resolve, _fetcher(FILES, calls))
    assert again.finished and calls == []


def test_include_picks_one_file(tmp_path):
    calls = []
    progress = _run(_spec(tmp_path, ["*.json"]), modelscope.resolver(lambda url, headers=None: _listing()), _fetcher(FILES, calls))
    assert progress.finished and len(calls) == 1
    assert not (tmp_path / "ms" / "model.safetensors").exists()


def test_a_sha256_mismatch_fails_and_removes_the_file(tmp_path):
    bad = dict(FILES, **{"model.safetensors": b"tampered"})
    progress = _run(_spec(tmp_path), modelscope.resolver(lambda url, headers=None: _listing()), _fetcher(bad, []))
    assert progress.failed and not progress.transient
    assert "does not match" in progress.error
    assert not (tmp_path / "ms" / "model.safetensors").exists()


def test_an_unsafe_path_from_the_api_is_refused(tmp_path):
    listing = _listing(extra=[{"Path": "../escape.txt", "Size": 1, "Sha256": "", "Type": "blob"}])
    progress = _run(_spec(tmp_path), modelscope.resolver(lambda url, headers=None: listing), _fetcher(FILES, []))
    assert progress.failed and "outside the item folder" in progress.error
    assert not (tmp_path / "escape.txt").exists()


def test_saved_item_spec_command_and_checksums(tmp_path):
    item = build_custom_item(
        {"method": "modelscope", "src": "qwen/tiny", "name": "Tiny", "suite": 1, "include": ["config.json"],
         "files": [{"path": "config.json", "size": 9}], "snapshot_bytes": 709},
        "01-llms",
    )
    assert item["method"] == "modelscope" and item["kind"] == "modelscope"
    spec = build_spec(item, str(tmp_path), {})
    assert spec.repo_id == "qwen/tiny" and spec.is_file is False
    rows = upstream_files(item, lambda url, token=None: _listing())
    assert [row["path"] for row in rows] == ["config.json"]
    assert rows[0]["sha256"] == _sha(FILES["config.json"]) and rows[0]["source"] == "modelscope"


def test_api_saves_a_modelscope_item_and_refuses_a_bad_id(tmp_path):
    catalog_count = len(json.loads(CATALOG.read_text(encoding="utf-8"))["items"])
    app = create_app(make_config(tmp_path))
    with TestClient(app, headers=AUTH) as client:
        body = {"name": "Tiny", "suite": 1, "tier": "opt", "method": "modelscope", "src": "qwen/tiny", "license": "apache-2.0"}
        saved = client.post("/api/custom", json=body)
        assert saved.status_code == 200, saved.text
        assert saved.json()["item"]["method"] == "modelscope"
        bad = client.post("/api/custom", json=dict(body, src="qwen/../tiny"))
        assert bad.status_code == 400
    assert len(json.loads(CATALOG.read_text(encoding="utf-8"))["items"]) == catalog_count


def test_pause_stops_between_files(tmp_path):
    spec = _spec(tmp_path)
    handle = MultiFileHandle.__new__(MultiFileHandle)
    handle.spec, handle.limiter, handle.label = spec, RateLimiter(FakeClock()), "files"
    handle.resolve = modelscope.resolver(lambda url, headers=None: _listing())
    handle.control, handle.progress = Control(), Progress()

    def fetch(child, limiter, control, progress):
        Path(child.dest).parent.mkdir(parents=True, exist_ok=True)
        Path(child.dest).write_bytes(FILES[Path(child.dest).name])
        progress.finished = True
        control.pause.set()

    handle.fetcher = fetch
    handle._run()
    assert handle.progress.paused and not handle.progress.finished
