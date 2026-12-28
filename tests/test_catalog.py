import importlib.util
import json
import re
from pathlib import Path

from app.main import ROOT

CATALOG_PATH = ROOT / "data" / "catalog.json"
HF_OR_GH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
HTTP_URL = re.compile(r"^https://[^\s]+$")
EXPECTED_COUNTS = {1: 23, 2: 24, 3: 14, 4: 9, 5: 12, 6: 13, 7: 20, 8: 14, 9: 24, 10: 19, 11: 102, 12: 15}
SOLO_SRCS = {
    "Qwen/Qwen4-35B-A3B",
    "deepseek-ai/DeepSeek-V4.1-Flash-1017",
    "deepseek-ai/DeepSeek-V4-Flash-0731",
    "deepseek-ai/DeepSeek-V4-Pro-0813",
    "deepseek-ai/DeepSeek-V4-Pro",
    "moonshotai/Kimi-K3.1-Pro",
    "zai-org/GLM-5.3",
    "zai-org/GLM-5.3-Flash",
    "XiaomiMiMo/MiMo-V2.6-Pro-RL",
    "MiniMaxAI/MiniMax-H3",
    "tencent/HunyuanVideo-1.5",
    "Lightricks/LTX-2.5",
    "Wan-AI/Wan2.2-T2V-A14B",
    "Wan-AI/Wan2.2-I2V-A14B",
}


def catalog():
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))


def test_catalog_has_every_verified_item():
    data = catalog()
    items = data["items"]
    assert len(items) == data["item_count"]
    assert data["item_count"] >= 289
    assert len({item["id"] for item in items}) == len(items)
    assert len({item["catalog_key"] for item in items}) == len(items)
    assert data["unverified"] == []
    assert all(item.get("category") for item in items)
    counts = {}
    for item in items:
        counts[item["suite"]] = counts.get(item["suite"], 0) + 1
    assert set(counts) == set(EXPECTED_COUNTS)
    assert all(counts[suite] >= EXPECTED_COUNTS[suite] for suite in EXPECTED_COUNTS)
    assert "\u2014" not in json.dumps(data)
    assert "\u2013" not in json.dumps(data)


def test_sources_and_urls_are_well_formed():
    items = catalog()["items"]
    for item in items:
        assert item["kind"] in {"hf", "gh", "web"}
        assert item["tier"] in {"core", "crown", "opt"}
        assert item["method"] in {"hf_snapshot", "hf_files", "git", "http", "docker", "pip", "manual"}
        assert item["gb"] >= 0
        if item["kind"] in {"hf", "gh"}:
            assert HF_OR_GH.fullmatch(item["src"]), item["src"]
        if item["method"] == "http":
            assert HTTP_URL.fullmatch(item["download_url"]), item
            assert item["relpath"] and ".." not in item["relpath"]
        if item["method"] in {"hf_snapshot", "hf_files", "git", "pip", "docker", "manual"}:
            assert item["relpath"] and ".." not in item["relpath"]
            assert not item["relpath"].startswith("/")
        if item["suite"] == 3 and item["method"].startswith("hf"):
            assert item["include"] == []
    urls = [item["download_url"] for item in items if item["method"] == "http"]
    assert len(urls) == 31
    assert len(set(urls)) == 31
    hosts = {url.split("/")[2] for url in urls}
    assert hosts <= {"github.com", "download.kiwix.org"}


def test_started_gated_manual_and_solo_packs():
    data = catalog()
    items = data["items"]
    assert not [item for item in items if item["started"]], "no item should ship marked as started"
    assert {item["src"] for item in items if item["gated"] and item["suite"] != 11} == {"Lightricks/LTX-2.5"}
    assert {item["src"] for item in items if item["gated"] and item["suite"] == 11} == {
        "orcarouter/Qwen3.8-27B-Uncensored-GGUF",
        "orcarouter/Qwen4-35B-A3B-abliterated-GGUF",
        "orcarouter/Inkling-2-Mini-abliterated-GGUF",
        "orcarouter/Flint-abliterated-GGUF",
    }
    manual = [item for item in items if item["method"] == "manual"]
    assert len(manual) == 5
    assert not any(item["name"].startswith("7-Zip") for item in manual)
    assert any(item["name"].startswith("LM Studio") for item in manual)
    assert all(item.get("relpath") for item in manual)
    by_id = {item["id"]: item for item in manual}
    assert by_id["s09-020"]["download_url"] == "https://lmstudio.ai/download/latest/win32/x64"
    assert by_id["s10-001"]["download_url"].endswith("cuda_13.5.0_windows_x86_64.exe")
    assert by_id["s10-003"]["download_url"].endswith("python-3.14.11-amd64.exe")
    assert by_id["s10-002"]["download_url"] is None
    assert by_id["s10-006"]["download_url"] is None
    packs_for = {}
    for pack in data["packs"]:
        for item_id in pack["item_ids"]:
            packs_for.setdefault(item_id, []).append(pack)
    downloadable = [item for item in items if item["method"] != "manual"]
    assert all(len(packs_for[item["id"]]) == 1 for item in downloadable)
    for src in SOLO_SRCS:
        matches = [item for item in items if item["src"] == src]
        assert matches, src
        for item in matches:
            pack = packs_for[item["id"]][0]
            assert pack["item_ids"] == [item["id"]], item["name"]
    numbers = [pack["number"] for pack in data["packs"]]
    assert numbers == list(range(1, len(numbers) + 1))
    groups = {}
    for item in items:
        if item["companion_group"]:
            groups.setdefault(item["companion_group"], []).append(item["id"])
    assert set(groups) == {"flux2-klein-4b", "z-image-turbo", "qwen-image-edit-2511"}
    for ids in groups.values():
        assert len(ids) == 3
        pack_ids = {packs_for[item_id][0]["id"] for item_id in ids}
        assert len(pack_ids) == 1


def test_known_urls_were_not_rewritten():
    items = {item["name"]: item for item in catalog()["items"]}
    opencode = items["OpenCode v2.5.1 Windows x64"]
    assert opencode["download_url"] == "https://github.com/anomalyco/opencode/releases/download/v2.5.1/opencode-windows-x64.zip"
    wiki = items["Wikipedia English, all, with pictures (2026-08)"]
    assert wiki["download_url"] == "https://download.kiwix.org/zim/wikipedia/wikipedia_en_all_maxi_2026-08.zim"
    qwen = items["Qwen4-35B-A3B Q4_K_M GGUF + vision projector"]
    assert qwen["src"] == "ggml-org/Qwen4-35B-A3B-GGUF"
    assert qwen["include"] == ["*Q4_K_M*", "mmproj*"]
    heretic = items["DavidAU Qwen3.8-27B Ultimate Heretic Q4_K_M GGUF + vision projector"]
    assert heretic["include"][0] == "Qwen3.8-27B-Ultimate-Heretic-2.1ARA-Uncn-Turbo-Brilli-50x-AGI-NEO-MTP-Q4_K_M.gguf"
    image = items["Qwen-Image 2.1 Uncensored Q4_K_M GGUF with text encoder and VAE"]
    assert image["include"][0] == "qwen-image-2.1-turbo-Q4_K_M.gguf"
    dealign = next(item for item in catalog()["items"] if item["id"] == "s11-071")
    atomic = next(item for item in catalog()["items"] if item["id"] == "s11-069")
    assert dealign["relpath"].casefold() != atomic["relpath"].casefold()
    assert dealign["relpath"] == "11-uncensored/dealignai-Qwen4-35B-A3B-UNCENSORED-GGUF"
    assert items["LTX-2.5 (video with synced audio)"]["src"] == "Lightricks/LTX-2.5"
    docker = items["vLLM Docker image (vllm/vllm-openai)"]
    assert docker["docker_image"] == "vllm/vllm-openai:latest"


def test_catalog_matches_source_extract_when_present():
    source = Path("/agent/uploads/ai-archive-catalog_8039.txt")
    if not source.exists():
        import pytest

        pytest.skip("verified source catalog is not on this machine")
    spec = importlib.util.spec_from_file_location("extract_catalog", ROOT / "tools" / "extract_catalog.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    generated = module.extract(source.read_text(encoding="utf-8"))
    assert generated == catalog()
