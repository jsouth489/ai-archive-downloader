"""Catalog refresh and validation, with mocked Hugging Face and GitHub replies."""

from __future__ import annotations

import json
from pathlib import Path

from app.categories import assign_category, assign_taxonomy
from tools.refresh_catalog import bump_version, include_problems, main, refresh, sort_catalog_items, validate_catalog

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
    assert catalog["version"] == "2026-12-28"
    assert catalog["verified_on"] == "2026-12-28"


def test_validate_catalog_catches_schema_and_metadata_problems():
    catalog = _catalog()
    catalog["items"][0]["license"] = ""
    catalog["items"][0]["relpath"] = "../escape"
    catalog["item_count"] = 99
    problems = validate_catalog(catalog)
    assert any("license" in problem for problem in problems)
    assert any("leaves the archive" in problem for problem in problems)
    assert any("item_count" in problem for problem in problems)


def test_validate_catalog_catches_relpath_sort_and_collision_problems():
    catalog = _catalog()
    catalog["items"][0]["relpath"] = None
    problems = validate_catalog(catalog)
    assert any("no relpath" in problem for problem in problems)

    catalog = _catalog()
    twin = _item(id="s01-002", catalog_key="1:Twin", name="Twin", relpath="01-llms/demo-model")
    catalog["items"].append(twin)
    catalog["item_count"] = 2
    catalog["packs"].append({"id": "p02", "number": 2, "title": "Twin", "suite": 1, "giant": False, "custom": False, "item_ids": ["s01-002"], "gb": 1.0})
    problems = validate_catalog(catalog)
    assert any("case-insensitive" in problem for problem in problems)

    catalog = _catalog()
    later = _item(id="s01-002", catalog_key="1:Alpha", name="Alpha Model", maker="Acme", relpath="01-llms/Alpha")
    catalog["items"].append(later)
    catalog["item_count"] = 2
    catalog["packs"].append({"id": "p02", "number": 2, "title": "Alpha", "suite": 1, "giant": False, "custom": False, "item_ids": ["s01-002"], "gb": 1.0})
    problems = validate_catalog(catalog)
    assert any("sorted alphabetically" in problem for problem in problems)
    sort_catalog_items(catalog)
    assert validate_catalog(catalog) == []
    assert [item["id"] for item in catalog["items"]] == ["s01-002", "s01-001"]


def test_include_patterns_must_match_an_upstream_file():
    item = _item(include=["*Q4_K_M*", "mmproj*"])
    assert include_problems(item, ["model-Q4_K_M.gguf", "mmproj-BF16.gguf"]) == []
    problems = include_problems(item, ["model-Q5_K_M.gguf"])
    assert any("matches no upstream files" in problem for problem in problems)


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
    demo = next(item for item in updated["items"] if item["src"] == "Qwen/Demo-Model")
    assert demo["license"] == "MIT"
    assert demo["gb"] == 2.0
    assert any(row["src"] == "Qwen/Brand-New-8B" for row in updated["items"])
    assert [item["name"] for item in updated["items"]] == sorted((item["name"] for item in updated["items"]), key=str.casefold)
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


def test_refresh_fails_when_an_include_pattern_matches_nothing():
    catalog = _catalog()
    catalog["items"][0]["include"] = ["missing-Q4_K_M.gguf"]
    catalog["items"][0]["method"] = "hf_files"
    fetch = FakeFetch({
        "https://huggingface.co/api/models/Qwen/Demo-Model": {
            "id": "Qwen/Demo-Model",
            "gated": False,
            "cardData": {"license": "apache-2.0"},
            "siblings": [{"rfilename": "model-Q5_K_M.gguf", "size": 1_000_000_000}],
        },
    })
    updated, report = refresh(catalog, fetch, today=TODAY, add_new=False)
    assert not report["ok"]
    assert any("matches no upstream files" in problem for problem in report["problems"])
    assert updated["version"] == "2026-12-12"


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


SHIPPED = Path(__file__).resolve().parents[1] / "data" / "catalog.json"
RELEASE_KEYS = {
    "ggml-org/llama.cpp": "b14000",
    "ollama/ollama": "v0.41.0",
    "vllm-project/vllm": "v9.9.9",
    "Comfy-Org/ComfyUI": "v0.49.1",
}


def _release(repo, tag, files):
    base = f"https://github.com/{repo}/releases/download/{tag}"
    return {"tag_name": tag, "assets": [{"name": name, "size": size, "browser_download_url": f"{base}/{name}"} for name, size in files]}


def _github_only(releases):
    return FakeFetch({f"https://api.github.com/repos/{repo}/releases/latest": body for repo, body in releases.items()})


def _shipped_with_releases(drop=()):
    """The real catalog, and a newer release for each runtime with every file renamed the way upstream does it."""
    catalog = json.loads(SHIPPED.read_text(encoding="utf-8"))
    releases = {}
    for repo, tag in RELEASE_KEYS.items():
        files = []
        for item in catalog["items"]:
            url = str(item.get("download_url") or "")
            if url.startswith(f"https://github.com/{repo}/releases/download/"):
                old_tag, name = url.split("/")[-2:]
                name = name.replace(old_tag, tag)
                if name not in drop:
                    files.append((name, 123_456_789))
        # Files that differ from a wanted one only by a number, listed first.
        decoys = [(f"llama-{tag}-bin-win-cuda-99.9-x64.zip", 1), (f"llama-{tag}-bin-win-cpu-arm64.zip", 1)] if "llama" in repo else []
        releases[repo] = _release(repo, tag, decoys + files)
    return catalog, _github_only(releases)


def _by_id(catalog):
    return {item["id"]: item for item in catalog["items"]}


def test_every_shipped_release_row_moves_to_its_own_file_in_the_new_release():
    catalog, fetch = _shipped_with_releases()
    before = _by_id(catalog)
    updated, report = refresh(catalog, fetch, today=TODAY, add_new=False)
    assert report["ok"], report["problems"]
    moved = 0
    for item_id, item in _by_id(updated).items():
        old = before[item_id]
        repo = next((repo for repo in RELEASE_KEYS if str(old["download_url"] or "").startswith(f"https://github.com/{repo}/releases/")), None)
        if repo is None:
            assert item["download_url"] == old["download_url"]
            assert item["name"] == old["name"]
            continue
        moved += 1
        tag = RELEASE_KEYS[repo]
        old_tag, old_file = old["download_url"].split("/")[-2:]
        assert item["download_url"] == f"https://github.com/{repo}/releases/download/{tag}/{old_file.replace(old_tag, tag)}"
        assert item["src"] == f"https://github.com/{repo}/releases/tag/{tag}"
        assert item["download_url"] in item["source_command"]
        assert old_tag not in item["name"] + item["catalog_key"] + item["download_url"]
        assert item["relpath"] == old["relpath"], "archives already hold the file at this path"
        assert (item["gb"], item["size_bytes_est"]) == (0.123, 123_456_789)
    assert moved == 13


def test_two_builds_never_end_up_on_the_same_file():
    catalog, fetch = _shipped_with_releases()
    updated, _report = refresh(catalog, fetch, today=TODAY, add_new=False)
    urls = [item["download_url"] for item in updated["items"] if item["download_url"]]
    assert len(urls) == len(set(urls))
    cuda = {item["name"]: item["download_url"] for item in updated["items"] if item["name"].startswith("llama.cpp b14000 Windows CUDA")}
    assert cuda["llama.cpp b14000 Windows CUDA 13.5 x64"].endswith("/llama-b14000-bin-win-cuda-13.5-x64.zip")
    assert cuda["llama.cpp b14000 Windows CUDA 12.4 x64"].endswith("/llama-b14000-bin-win-cuda-12.4-x64.zip")


def test_a_file_the_new_release_does_not_list_leaves_its_row_alone():
    gone = "llama-b14000-bin-win-cuda-12.4-x64.zip"
    catalog, fetch = _shipped_with_releases(drop=(gone,))
    before = _by_id(catalog)
    updated, report = refresh(catalog, fetch, today=TODAY, add_new=False)
    row = next(item for item in before.values() if str(item["download_url"]).endswith("llama-b13171-bin-win-cuda-12.4-x64.zip"))
    assert _by_id(updated)[row["id"]] == row
    assert any(row["id"] in line and gone in line for line in report["skipped"])


def test_only_the_projects_own_rows_follow_its_release():
    catalog, fetch = _shipped_with_releases()
    before = _by_id(catalog)
    updated, _report = refresh(catalog, fetch, today=TODAY, add_new=False)
    changed = {item_id for item_id, item in _by_id(updated).items() if item != before[item_id]}
    for item_id in changed:
        source = f"{before[item_id]['src']}".removeprefix("https://github.com/")
        assert any(source == repo or source.startswith(f"{repo}/releases/") for repo in RELEASE_KEYS), before[item_id]["name"]


def test_the_release_note_on_a_source_row_is_replaced_not_piled_up():
    catalog, fetch = _shipped_with_releases()
    first, _report = refresh(catalog, fetch, today=TODAY, add_new=False)
    later = _github_only({"ggml-org/llama.cpp": _release("ggml-org/llama.cpp", "b15000", [])})
    second, _report = refresh(first, later, today="2026-12-30", add_new=False)
    note = next(item["note"] for item in second["items"] if item["src"] == "ggml-org/llama.cpp")
    assert note.count("Latest upstream release") == 1
    assert note.endswith("Latest upstream release b15000.")
    third, report = refresh(second, later, today="2026-12-31", add_new=False)
    assert not report["changed"] and third["version"] == second["version"]


def test_refreshed_release_names_keep_their_reviewed_grouping():
    catalog, fetch = _shipped_with_releases()
    updated, _report = refresh(catalog, fetch, today=TODAY, add_new=False)
    for item in updated["items"]:
        fresh = assign_taxonomy(item)
        assert {key: fresh[key] for key in ("maker", "model_family", "section")} == {key: item[key] for key in ("maker", "model_family", "section")}
        assert assign_category(item) == item["category"], item["name"]
