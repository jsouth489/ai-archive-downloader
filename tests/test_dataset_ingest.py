"""P1-5: Hugging Face datasets and GitHub release assets in the Add Repo panel."""

import httpx
import pytest

from app.checksums import _hf_files
from app.custom_items import batch_identity, build_custom_item, find_duplicate
from app.downloaders import build_spec, hf_argv
from app.metadata import MetadataError, MetadataService, parse_repo_input
from app.revisions import upstream_head

HF = "https://hf.test"
GH = "https://gh.test"


def _service(routes: dict) -> MetadataService:
    def handler(request: httpx.Request) -> httpx.Response:
        key = str(request.url)
        if key not in routes:
            return httpx.Response(404, json={"error": "not found"})
        return httpx.Response(200, json=routes[key])

    return MetadataService(HF, GH, lambda: None, httpx.Client(transport=httpx.MockTransport(handler)))


def test_dataset_urls_parse_as_datasets_not_as_an_org():
    for text in ("https://huggingface.co/datasets/org/name", "datasets/org/name", "https://huggingface.co/datasets/org/name/tree/main"):
        parsed = parse_repo_input(text)
        assert parsed.kind == "hf"
        assert parsed.src == "org/name"
        assert parsed.repo_type == "dataset"
        assert parsed.page_url == "https://huggingface.co/datasets/org/name"
    model = parse_repo_input("org/name")
    assert model.repo_type == "model" and model.src == "org/name"


def test_spaces_parse_as_spaces_not_as_an_org():
    for text in ("https://huggingface.co/spaces/org/demo", "spaces/org/demo", "https://hf.co/spaces/org/demo/tree/main"):
        parsed = parse_repo_input(text)
        assert parsed.src == "org/demo" and parsed.repo_type == "space"
        assert parsed.page_url == "https://huggingface.co/spaces/org/demo"
    with pytest.raises(MetadataError):
        parse_repo_input("https://huggingface.co/spaces/org")


def test_space_inspect_download_and_duplicates(tmp_path):
    service = _service({
        f"{HF}/api/spaces/org/demo": {"id": "org/demo", "sdk": "gradio"},
        f"{HF}/api/spaces/org/demo/tree/main?recursive=1": [{"type": "file", "path": "app.py", "size": 900}],
    })
    result = service.inspect("https://huggingface.co/spaces/org/demo")
    assert result["repo_type"] == "space" and result["note"] == "Hugging Face Space (gradio)"
    item = build_custom_item({"method": "hf_snapshot", "src": "org/demo", "name": "Demo", "suite": 1, "repo_type": "space"}, "01-llms")
    argv = hf_argv(build_spec(item, str(tmp_path), {}))
    assert argv[argv.index("--repo-type") + 1] == "space"
    model = {"method": "hf_snapshot", "src": "org/demo", "include": []}
    method, src, include = batch_identity(parse_repo_input("spaces/org/demo"))
    assert src == "spaces/org/demo" and find_duplicate([model], method, src, include) is None
    assert find_duplicate([item], method, src, include) is item


def test_dataset_inspect_reads_the_dataset_api():
    service = _service({
        f"{HF}/api/datasets/org/name": {"id": "org/name", "usedStorage": 2000},
        f"{HF}/api/datasets/org/name/tree/main?recursive=1": [
            {"type": "file", "path": "data/train.parquet", "size": 1500},
            {"type": "file", "path": "README.md", "size": 500},
        ],
    })
    result = service.inspect("https://huggingface.co/datasets/org/name")
    assert result["repo_type"] == "dataset"
    assert result["src"] == "org/name"
    assert {row["path"] for row in result["files"]} == {"data/train.parquet", "README.md"}


def test_saved_dataset_downloads_with_repo_type_dataset(tmp_path):
    item = build_custom_item(
        {"method": "hf_snapshot", "src": "org/name", "name": "Data", "suite": 1, "repo_type": "dataset", "snapshot_bytes": 2000},
        "01-llms",
    )
    assert item["src"] == "org/name"
    assert item["repo_type"] == "dataset"
    argv = hf_argv(build_spec(item, str(tmp_path), {}))
    assert argv[argv.index("--repo-type") + 1] == "dataset"
    plain = build_custom_item({"method": "hf_snapshot", "src": "org/name", "name": "Model", "suite": 1}, "01-llms")
    assert "repo_type" not in plain
    assert "--repo-type" not in hf_argv(build_spec(plain, str(tmp_path), {}))


def test_dataset_and_model_with_the_same_name_are_not_duplicates():
    dataset = {"method": "hf_snapshot", "src": "org/name", "include": [], "repo_type": "dataset"}
    method, src, include = batch_identity(parse_repo_input("org/name"))
    assert find_duplicate([dataset], method, src, include) is None
    method, src, include = batch_identity(parse_repo_input("datasets/org/name"))
    assert find_duplicate([dataset], method, src, include) is dataset


def test_checksums_and_revisions_use_the_dataset_api():
    seen = []

    def fetch(url, token=None):
        seen.append(url)
        if "/tree/" in url:
            return [{"type": "file", "path": "a.parquet", "size": 3, "lfs": {"sha256": "a" * 64, "size": 3}}]
        return {"sha": "b" * 40}

    item = {"method": "hf_snapshot", "src": "org/name", "repo_type": "dataset"}
    rows = _hf_files(item, fetch, None)
    assert rows and rows[0]["sha256"] == "a" * 64
    assert upstream_head(item, fetch)["sha"] == "b" * 40
    assert all("/api/datasets/org/name" in url for url in seen)


def test_github_inspect_lists_latest_release_assets():
    service = _service({
        f"{GH}/repos/owner/tool": {"name": "tool", "size": 10, "license": {"spdx_id": "MIT"}, "html_url": "https://github.com/owner/tool"},
        f"{GH}/repos/owner/tool/releases/latest": {
            "tag_name": "v2.0",
            "assets": [
                {"name": "tool-win.zip", "size": 1000, "browser_download_url": "https://github.com/owner/tool/releases/download/v2.0/tool-win.zip"},
                {"name": "tool-linux.tar.gz", "size": 2000, "browser_download_url": "https://github.com/owner/tool/releases/download/v2.0/tool-linux.tar.gz"},
                {"name": "elsewhere.bin", "size": 5, "browser_download_url": "https://example.com/elsewhere.bin"},
            ],
        },
    })
    result = service.inspect("https://github.com/owner/tool")
    assert result["method"] == "git"
    assert result["release_tag"] == "v2.0"
    names = {row["path"]: row for row in result["files"]}
    assert set(names) == {"tool-win.zip", "tool-linux.tar.gz"}
    assert names["tool-win.zip"]["url"].endswith("/v2.0/tool-win.zip")
    assert names["tool-win.zip"]["asset"] is True


def test_github_repo_without_a_release_still_clones():
    service = _service({f"{GH}/repos/owner/src": {"name": "src", "size": 1}})
    result = service.inspect("https://github.com/owner/src")
    assert result["method"] == "git"
    assert result["files"] == []


def test_api_saves_a_dataset_and_rejects_an_unknown_repo_type(client):
    body = {"name": "Data", "suite": 1, "method": "hf_snapshot", "src": "org/name", "repo_type": "dataset", "snapshot_bytes": 10}
    saved = client.post("/api/custom", json=body).json()["item"]
    assert saved["repo_type"] == "dataset" and saved["src"] == "org/name"
    bad = client.post("/api/custom", json=dict(body, repo_type="weird", src="org/other"))
    assert bad.status_code == 400
    exported = client.get("/api/export").json()
    item = dict(exported["custom_items"]["items"][0], id="custom-imported", repo_type="weird")
    result = client.post("/api/import", json={"custom_items": {"items": [item], "packs": []}}).json()
    assert result["rejected_count"] == 1
