"""P2-6: Ollama library models saved as blobs plus manifest.json, with no Ollama install."""

import hashlib
import json
from pathlib import Path

import httpx
import pytest

from app.checksums import upstream_files
from app.commands import display_command
from app.custom_items import batch_identity, build_custom_item
from app.downloaders import DownloadSpec, build_spec
from app.manifest import offline_restore
from app.metadata import MetadataError, MetadataService, parse_repo_input
from app.sources import ollama
from app.sources.multifile import MultiFileHandle
from app.throttle import RateLimiter
from tests.conftest import FakeClock

MODEL = b"gguf-weights" * 50
TEMPLATE = b"{{ .Prompt }}"
CONFIG = b'{"model_format": "gguf"}'


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


BLOBS = {_digest(MODEL): MODEL, _digest(TEMPLATE): TEMPLATE, _digest(CONFIG): CONFIG}
MANIFEST = {
    "schemaVersion": 2,
    "mediaType": ollama.MANIFEST_TYPE,
    "config": {"mediaType": "application/vnd.docker.container.image.v1+json", "digest": _digest(CONFIG), "size": len(CONFIG)},
    "layers": [
        {"mediaType": "application/vnd.ollama.image.model", "digest": _digest(MODEL), "size": len(MODEL)},
        {"mediaType": "application/vnd.ollama.image.template", "digest": _digest(TEMPLATE), "size": len(TEMPLATE)},
    ],
}


def _fetcher(blobs, calls):
    def fetch(spec, limiter, control, progress):
        calls.append(spec.url)
        data = blobs[spec.url.rsplit("/", 1)[-1]]
        Path(spec.dest).parent.mkdir(parents=True, exist_ok=True)
        Path(spec.dest).write_bytes(data)
        progress.finished = True

    return fetch


def _run(tmp_path, blobs, manifest=MANIFEST):
    spec = DownloadSpec(item_id="ol", method="ollama", dest=str(tmp_path / "ol"), is_file=False, label="llama", repo_id="library/llama3.2:1b")
    calls = []
    handle = MultiFileHandle(spec, RateLimiter(FakeClock()), ollama.resolver(lambda url, headers=None: manifest), fetcher=_fetcher(blobs, calls))
    handle.join(10)
    return handle.poll(), calls


def test_ollama_inputs_parse():
    for text in ("https://ollama.com/library/llama3.2:1b", "ollama:llama3.2:1b", "library/llama3.2:1b", "https://ollama.com/llama3.2:1b"):
        parsed = parse_repo_input(text)
        assert (parsed.kind, parsed.src) == ("ollama", "library/llama3.2:1b"), text
    assert parse_repo_input("ollama:qwen3").src == "library/qwen3:latest"
    assert batch_identity(parse_repo_input("ollama:qwen3")) == ("ollama", "library/qwen3:latest", [])
    with pytest.raises(MetadataError):
        parse_repo_input("ollama:a/b/c")
    assert ollama.manifest_url("library/llama3.2:1b") == "https://registry.ollama.ai/v2/library/llama3.2/manifests/1b"


def test_inspect_reads_the_registry_manifest():
    seen = []

    def handler(request):
        seen.append(request)
        if str(request.url) == ollama.manifest_url("library/llama3.2:1b"):
            return httpx.Response(200, json=MANIFEST)
        return httpx.Response(404, json={})

    service = MetadataService("https://hf.test", "https://gh.test", lambda: "hf-secret-token", httpx.Client(transport=httpx.MockTransport(handler)))
    result = service.inspect("ollama:llama3.2:1b")
    assert result["method"] == "ollama" and result["snapshot_bytes"] == len(MODEL) + len(TEMPLATE) + len(CONFIG)
    assert len(result["files"]) == 3 and all(row["path"].startswith("blobs/sha256-") for row in result["files"])
    assert seen[0].headers["accept"] == ollama.MANIFEST_TYPE
    assert "authorization" not in {key.lower() for key in seen[0].headers}


def test_download_writes_blobs_and_manifest(tmp_path):
    progress, calls = _run(tmp_path, BLOBS)
    assert progress.finished, progress.error
    for digest, data in BLOBS.items():
        assert (tmp_path / "ol" / "blobs" / ("sha256-" + digest.split(":")[1])).read_bytes() == data
    assert json.loads((tmp_path / "ol" / "manifest.json").read_text(encoding="utf-8")) == MANIFEST
    assert all(url.startswith("https://registry.ollama.ai/v2/library/llama3.2/blobs/sha256:") for url in calls)
    again, calls = _run(tmp_path, BLOBS)
    assert again.finished and calls == []


def test_a_blob_that_does_not_match_its_digest_fails(tmp_path):
    bad = dict(BLOBS, **{_digest(MODEL): b"swapped"})
    progress, _ = _run(tmp_path, bad)
    assert progress.failed and "does not match" in progress.error
    assert not (tmp_path / "ol" / "manifest.json").exists()


def test_an_unexpected_digest_is_refused(tmp_path):
    manifest = dict(MANIFEST, layers=[{"mediaType": "x", "digest": "sha256:../../etc", "size": 1}])
    progress, calls = _run(tmp_path, BLOBS, manifest)
    assert progress.failed and calls == []


def test_saved_item_command_restore_and_checksums(tmp_path):
    item = build_custom_item({"method": "ollama", "src": "library/llama3.2:1b", "name": "Llama 1B", "suite": 1}, "01-llms")
    assert item["kind"] == "ollama"
    assert build_spec(item, str(tmp_path), {}).repo_id == "library/llama3.2:1b"
    assert "ollama pull llama3.2:1b" in display_command(item, str(tmp_path))
    assert ":" not in item["relpath"]
    assert "manifest.json" in offline_restore(item, {}, tmp_path)
    rows = upstream_files(item, lambda url, token=None: MANIFEST)
    assert {row["sha256"] for row in rows} == {digest.split(":")[1] for digest in BLOBS}
