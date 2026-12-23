"""Catalog refresh and validation, with mocked Hugging Face and GitHub replies."""

from __future__ import annotations

import json
from pathlib import Path

from tools.refresh_catalog import bump_version, main, refresh, validate_catalog

TODAY = "2026-12-23"


def _item(**overrides):
    row = {
        "id": "s01-001",
        "catalog_key": "1:Demo Model",
        "suite": 1,
        "name": "Demo Model",
        "src": "Qwen/Demo-Model",
        "kind": "hf",
        "license": "Apache 2.0",
        "gb": 1.0,
        "size_bytes_est": 1000000000,
        "tier": "core",
        "note": "Fixture row.",
        "include": [],
        "exclude": [],
        "leaf": "Demo-Model",
        "relpath": "01-llms/Demo-Model",
        "download_url": None,
        "method": "hf_snapshot",
        "started": False,
        "estimated": False,
        "gated": False,
        "companion_group": None,
        "bundles_companions": False,
        "packages": [],
        "docker_image": None,
        "helper_command": None,
        "source_command": None,
        "custom": False,
        "category": "open_weight_model",
        "maker": "Qwen",
        "model_family": "Demo",
        "related_makers": ["Qwen"],
        "related_models": [],
        "section": "open_weight_models",
        "tags": [],
    }
    row.update(overrides)
    return row


def _catalog():
    return {
        "version": "2026-12-12",
        "verified_on": "2026-12-12",
        "title": "Fixture catalog",
        "suites": [{"n": 1, "short": "LLMs", "title": "LLMs", "intro": "Fixture", "dir": "01-llms", "warning": None}],
        "warnings": {},
        "items": [_item()],
        "packs": [{"id": "p01", "number": 1, "title": "Demo Model", "suite": 1, "giant": False, "custom": False, "item_ids": ["s01-001"], "gb": 1.0}],
        "item_count": 1,
        "unverified": [],
    }


class FakeFetch:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def __call__(self, url):
        self.calls.append(url)
        if url not in self.pages:
            raise FileNotFoundError(url)
        return self.pages[url]


def test_shipped_catalog_validates():
    catalog = json.loads((Path(__file__).resolve().parents[1] / "data" / "catalog.json").read_text(encoding="utf-8"))
    assert validate_catalog(catalog) == []


def test_validate_catalog_catches_schema_and_metadata_problems():
    catalog = _catalog()
    catalog["items"][0]["license"] = ""
    catalog["items"][0]["relpath"] = "../escape"
    catalog["item_count"] = 99
    problems = validate_catalog(catalog)
    assert any("license" in problem for problem in problems)
    assert any("leaves the archive" in problem for problem in problems)
    assert any("item_count" in problem for problem in problems)


def test_bump_version_uses_today_then_a_suffix():
    catalog = {"version": "2026-12-12", "verified_on": "2026-12-12"}
    assert bump_version(catalog, TODAY) == TODAY
    assert catalog["verified_on"] == TODAY
    assert bump_version(catalog, TODAY) == f"{TODAY}.2"
    assert bump_version(catalog, TODAY) == f"{TODAY}.3"


def test_refresh_adds_a_new_model_and_updates_license(tmp_path):
    catalog = _catalog()
    fetch = FakeFetch({
        "https://huggingface.co/api/models/Qwen/Demo-Model": {
            "id": "Qwen/Demo-Model",
            "gated": False,
            "cardData": {"license": "mit"},
            "siblings": [{"rfilename": "model.safetensors", "size": 2_000_000_000}],
        },
        "https://huggingface.co/api/models?author=Qwen&sort=lastModified&limit=8&full=true": [
            {"id": "Qwen/Demo-Model", "cardData": {"license": "mit"}},
            {
                "id": "Qwen/Brand-New-8B",
                "gated": False,
                "cardData": {"license": "apache-2.0"},
                "siblings": [{"size": 4_000_000_000}],
            },
        ],
        "https://huggingface.co/api/models?author=deepseek-ai&sort=lastModified&limit=8&full=true": [],
        "https://huggingface.co/api/models?author=meta-llama&sort=lastModified&limit=8&full=true": [],
        "https://huggingface.co/api/models?author=mistralai&sort=lastModified&limit=8&full=true": [],
        "https://huggingface.co/api/models?author=black-forest-labs&sort=lastModified&limit=8&full=true": [],
        "https://huggingface.co/api/models?author=moonshotai&sort=lastModified&limit=8&full=true": [],
        "https://huggingface.co/api/models?author=google&sort=lastModified&limit=8&full=true": [],
        "https://huggingface.co/api/models?author=nvidia&sort=lastModified&limit=8&full=true": [],
        "https://huggingface.co/api/models?author=zai-org&sort=lastModified&limit=8&full=true": [],
        "https://api.github.com/repos/ggml-org/llama.cpp/releases/latest": {"tag_name": "b99999", "assets": []},
        "https://api.github.com/repos/ollama/ollama/releases/latest": {"tag_name": "v0.0.0", "assets": []},
        "https://api.github.com/repos/vllm-project/vllm/releases/latest": {"tag_name": "v0.0.0", "assets": []},
        "https://api.github.com/repos/Comfy-Org/ComfyUI/releases/latest": {"tag_name": "v0.0.0", "assets": []},
    })
    updated, report = refresh(catalog, fetch, today=TODAY)
    assert report["ok"] and report["changed"]
    assert updated["version"] == TODAY
    assert updated["items"][0]["license"] == "MIT"
    assert updated["items"][0]["gb"] == 2.0
    assert any(row["src"] == "Qwen/Brand-New-8B" for row in updated["items"])
    assert updated["item_count"] == 2
    assert validate_catalog(updated) == []
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(catalog), encoding="utf-8")
    assert main(["--catalog", str(path), "--validate-only"]) == 0


def test_refresh_skips_models_without_a_license():
    catalog = _catalog()
    fetch = FakeFetch({
        "https://huggingface.co/api/models/Qwen/Demo-Model": {"id": "Qwen/Demo-Model", "cardData": {"license": "apache-2.0"}},
        "https://huggingface.co/api/models?author=Qwen&sort=lastModified&limit=8&full=true": [
            {"id": "Qwen/No-License-Model", "cardData": {}},
        ],
    })
    updated, report = refresh(catalog, fetch, today=TODAY)
    assert report["ok"]
    assert all(item["src"] != "Qwen/No-License-Model" for item in updated["items"])
    assert any("no license" in row for row in report["skipped"])


def test_refresh_with_no_upstream_changes_keeps_the_version():
    catalog = _catalog()
    fetch = FakeFetch({
        "https://huggingface.co/api/models/Qwen/Demo-Model": {
            "id": "Qwen/Demo-Model",
            "gated": False,
            "cardData": {"license": "apache-2.0"},
            "siblings": [{"size": 1_000_000_000}],
        },
        "https://huggingface.co/api/models?author=Qwen&sort=lastModified&limit=8&full=true": [
            {"id": "Qwen/Demo-Model", "cardData": {"license": "apache-2.0"}},
        ],
    })
    updated, report = refresh(catalog, fetch, today=TODAY)
    assert report["ok"] and not report["changed"]
    assert updated["version"] == "2026-12-12"


def test_validate_only_fails_on_a_broken_catalog(tmp_path, capsys):
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"items": []}), encoding="utf-8")
    assert main(["--catalog", str(path), "--validate-only"]) == 1
    assert "validation failed" in capsys.readouterr().err.lower()
