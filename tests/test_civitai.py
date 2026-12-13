"""P2-5: Civitai files as hashed http downloads, with a token slot of their own."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.checksums import upstream_files
from app.custom_items import build_custom_item
from app.downloaders import Control, DownloadSpec, Progress, RealDownloader, build_spec, download_http
from app.main import create_app
from app.metadata import MetadataError, MetadataService, parse_repo_input
from app.sources import civitai
from app.throttle import RateLimiter
from tests.conftest import AUTH, FakeClock, make_config

SHA = "A" * 64
FILE = {
    "id": 9, "name": "tinyStyle_v2.safetensors", "sizeKB": 2048, "type": "Model", "primary": True,
    "downloadUrl": "https://civitai.com/api/download/models/456", "hashes": {"SHA256": SHA, "AutoV2": "ABC"},
}
VAE = {"id": 10, "name": "vae.pt", "sizeKB": 10, "type": "VAE", "primary": False, "downloadUrl": "https://civitai.com/api/download/models/456?type=VAE", "hashes": {}}
ELSEWHERE = {"id": 11, "name": "x.bin", "sizeKB": 1, "type": "Model", "downloadUrl": "https://evil.example/x.bin", "hashes": {"SHA256": SHA}}
VERSION = {"id": 456, "modelId": 123, "name": "v2", "baseModel": "SDXL 1.0", "files": [FILE, VAE, ELSEWHERE], "model": {"name": "Tiny Style", "type": "LORA", "nsfw": False}}
MODEL = {"id": 123, "name": "Tiny Style", "type": "LORA", "allowCommercialUse": ["Image"], "allowDerivatives": True, "modelVersions": [VERSION]}


def _service(seen, token=None):
    routes = {f"{civitai.API}/models/123": MODEL, f"{civitai.API}/model-versions/456": VERSION}

    def handler(request):
        seen.append(request)
        key = str(request.url)
        return httpx.Response(200, json=routes[key]) if key in routes else httpx.Response(404, json={})

    return MetadataService("https://hf.test", "https://gh.test", lambda: "hf-secret", httpx.Client(transport=httpx.MockTransport(handler)), civitai_token_getter=lambda: token)


def test_civitai_inputs_parse():
    assert parse_repo_input("https://civitai.com/models/123/tiny-style").src == "123@"
    assert parse_repo_input("https://civitai.com/models/123?modelVersionId=456").src == "123@456"
    direct = parse_repo_input("https://civitai.com/api/download/models/456")
    assert direct.kind == "civitai" and direct.src == "@456" and direct.download_url.endswith("/456")
    assert parse_repo_input("civitai:123@456").src == "123@456"
    for bad in ("https://civitai.com/user/someone", "civitai:abc"):
        with pytest.raises(MetadataError):
            parse_repo_input(bad)


@pytest.mark.parametrize("query", ["https://civitai.com/models/123", "https://civitai.com/models/123?modelVersionId=456", "https://civitai.com/api/download/models/456"])
def test_inspect_returns_the_version_files_and_published_sha256(query):
    seen = []
    result = _service(seen).inspect(query)
    assert result["kind"] == "civitai" and result["method"] == "http" and result["source"] == "civitai"
    assert result["download_url"] == FILE["downloadUrl"] and result["sha256"] == SHA.lower()
    assert result["file_name"] == FILE["name"] and result["preferred_file"] == FILE["name"]
    assert [row["path"] for row in result["files"]] == [FILE["name"], VAE["name"]]  # the other host is dropped
    assert "commercial use: Image" in result["license"]
    assert all("authorization" not in {k.lower() for k in request.headers} for request in seen)


def test_inspect_sends_only_the_civitai_token_to_civitai():
    seen = []
    _service(seen, token="civ-secret").inspect("https://civitai.com/models/123")
    assert seen and all(request.headers.get("authorization") == "Bearer civ-secret" for request in seen)


def test_saved_item_feeds_the_http_checksum_path(tmp_path):
    item = build_custom_item(
        {"method": "http", "src": FILE["downloadUrl"], "download_url": FILE["downloadUrl"], "name": "Tiny Style v2", "suite": 4,
         "source": "civitai", "sha256": SHA, "file_name": FILE["name"], "gb": 0.002},
        "04-image",
    )
    assert item["source"] == "civitai" and item["sha256"] == SHA.lower()
    assert item["relpath"].endswith("/tinyStyle_v2.safetensors")
    assert build_spec(item, str(tmp_path), {}).source == "civitai"
    rows = upstream_files(item, lambda url, token=None: pytest.fail("no network needed"))
    assert rows == [{"path": FILE["name"], "sha256": SHA.lower(), "oid": "", "size": item["size_bytes_est"], "source": "civitai"}]


def test_token_slot_is_separate_and_never_in_the_export(tmp_path):
    app = create_app(make_config(tmp_path))
    with TestClient(app, headers=AUTH) as client:
        saved = client.post("/api/auth/token", json={"token": "civ-secret-123", "provider": "civitai"}).json()
        assert saved == {"provider": "civitai", "token_set": True, "remembered": False}
        state = client.get("/api/snapshot").json()
        assert state["civitai_token_set"] is True and state["token_set"] is False
        assert client.post("/api/auth/token", json={"token": "x", "provider": "other"}).status_code == 400
        assert "civ-secret-123" not in json.dumps(client.get("/api/export").json())
        assert app.state.queue._download_token({"source": "civitai", "method": "http"}) == "civ-secret-123"
        assert app.state.queue._download_token({"method": "hf_snapshot"}) is None
        client.delete("/api/auth/token?provider=civitai")
        assert app.state.civitai_tokens.get() is None
    assert "civ-secret-123" not in (tmp_path / "nas" / "_archive_state.json").read_text(encoding="utf-8")


def test_api_refuses_a_civitai_item_that_points_elsewhere(tmp_path):
    app = create_app(make_config(tmp_path))
    body = {"name": "Tiny", "suite": 4, "tier": "opt", "method": "http", "src": FILE["downloadUrl"], "download_url": FILE["downloadUrl"],
            "source": "civitai", "sha256": SHA, "file_name": FILE["name"]}
    with TestClient(app, headers=AUTH) as client:
        ok = client.post("/api/custom", json=body)
        assert ok.status_code == 200, ok.text
        assert ok.json()["item"]["sha256"] == SHA.lower()
        for change in ({"download_url": "https://evil.example/x", "src": "https://evil.example/x"}, {"sha256": "nothex"}, {"source": "somewhere"}, {"file_name": "../x"}):
            assert client.post("/api/custom", json=dict(body, **change)).status_code == 400, change


def test_the_civitai_token_is_never_sent_after_a_redirect(monkeypatch, tmp_path):
    seen = {}

    class Response:
        status = 200
        headers = {"Content-Length": "4"}

        def __init__(self):
            self.done = False

        def read(self, size):
            if self.done:
                return b""
            self.done = True
            return b"data"

    def fake_urlopen(request, timeout=60):
        seen["request"] = request
        return Response()

    monkeypatch.setattr("app.downloaders.urlopen", fake_urlopen)
    spec = DownloadSpec(item_id="c", method="http", dest=str(tmp_path / "f.bin"), is_file=True, label="c", url=FILE["downloadUrl"], source="civitai")
    progress = Progress()
    download_http(spec, RateLimiter(FakeClock()), Control(), progress, auth="civ-secret")
    request = seen["request"]
    assert progress.finished
    assert request.unredirected_hdrs.get("Authorization") == "Bearer civ-secret"
    assert "Authorization" not in request.headers  # urllib copies headers, not unredirected ones, to the redirect target
    other = DownloadSpec(item_id="d", method="http", dest=str(tmp_path / "g.bin"), is_file=True, label="d", url="https://elsewhere.example/g.bin")
    download_http(other, RateLimiter(FakeClock()), Control(), Progress(), auth="civ-secret")
    assert "Authorization" not in seen["request"].unredirected_hdrs


def test_real_downloader_keeps_the_token_off_the_command_line(monkeypatch, tmp_path):
    monkeypatch.setattr("app.downloaders.urlopen", lambda request, timeout=60: (_ for _ in ()).throw(OSError("offline in tests")))
    spec = DownloadSpec(item_id="c", method="http", dest=str(tmp_path / "f.bin"), is_file=True, label="c", url="https://civitai.com/api/download/models/1", source="civitai", http_engine="curl")
    started = []

    class Runner:
        def start(self, argv, env, cwd=None):
            started.append(argv)
            raise AssertionError("curl must not be used with a token")

    handle = RealDownloader(Runner()).start(spec, RateLimiter(FakeClock()), "civ-secret")
    handle._thread.join(5)
    assert type(handle).__name__ == "PythonHttpHandle" and handle.auth == "civ-secret" and not started
