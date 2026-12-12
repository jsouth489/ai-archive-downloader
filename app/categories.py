"""Asset categories for built-in catalog rows and custom repos."""

from __future__ import annotations

import re

CATEGORIES = [
    ("open_weight_model", "Open-Weight Models", "Open-Weight Models"),
    ("harness_runtime", "Harnesses & Runtimes", "Harnesses & Runtimes"),
    ("interface_ui", "Interfaces & UIs", "Interfaces & UIs"),
    ("config_files", "Configs, Prompts & Recipes", "Configs & Files"),
    ("encoders_vaes", "Encoders, VAEs & Companions", "Encoders & VAEs"),
    ("knowledge_datasets", "Knowledge Bases & Datasets", "Knowledge & Datasets"),
    ("installers_tools", "Installers & System Tools", "Installers & Tools"),
    ("custom", "Custom Repos", "Custom Repos"),
]

CATEGORY_IDS = {row[0] for row in CATEGORIES}
LABELS = {row[0]: row[1] for row in CATEGORIES}
PILL_LABELS = {row[0]: row[2] for row in CATEGORIES}

INTERFACE_NAMES = {
    "LM Studio installers (Windows, Linux, macOS)",
    "Open WebUI source",
    "Open WebUI Docker image",
    "ComfyUI v0.48.0 portable (NVIDIA)",
    "ComfyUI v0.48.0 portable (NVIDIA cu126)",
    "Kiwix Desktop source",
}


def assign_category(item: dict) -> str:
    """Classify a built-in catalog item. Custom rows keep the saved category."""
    if item.get("custom"):
        chosen = item.get("category") or "custom"
        return chosen if chosen in CATEGORY_IDS else "custom"
    name = item.get("name") or ""
    lower = name.lower()
    if name in INTERFACE_NAMES:
        return "interface_ui"
    if "text encoder" in lower or (re.search(r"\bvae\b", lower) and "bundle" not in lower):
        return "encoders_vaes"
    url = (item.get("download_url") or "") + " " + (item.get("src") or "")
    if (
        "download.kiwix.org" in url
        or "wikipedia" in lower
        or "stack overflow" in lower
        or "stack exchange" in lower
        or "devdocs" in lower
        or "mdn web docs" in lower
    ):
        return "knowledge_datasets"
    if lower.endswith((".json", ".yaml", ".yml", ".toml")) or any(
        token in lower for token in ("prompt", "recipe", "config file")
    ):
        return "config_files"
    method = item.get("method") or ""
    if (item.get("download_url") or "").lower().endswith((".gguf", ".safetensors")):
        return "open_weight_model"
    if method == "manual" or method in {"http", "pip"}:
        return "installers_tools"
    if method in {"git", "docker"}:
        return "harness_runtime"
    return "open_weight_model"


SECTIONS = [
    ("open_weight_models", "Open-Weight Models"),
    ("decision_models", "Decision & Specialized Models"),
    ("projects_harnesses", "Open-Source Projects & Harnesses"),
    ("configs_companions", "Configs, Open-Weight Files & Companions"),
    ("knowledge", "Knowledge Bases & Datasets"),
    ("installers", "Installers & System Tools"),
    ("custom", "Custom Repos"),
]

ORG_MAKER = {
    "Qwen": "Qwen",
    "QwenLM": "Qwen",
    "deepseek-ai": "DeepSeek",
    "google": "Google Gemma",
    "meta-llama": "Meta Llama",
    "mistralai": "Mistral",
    "black-forest-labs": "Black Forest Labs",
    "nvidia": "NVIDIA",
    "moonshotai": "Moonshot Kimi",
    "microsoft": "Microsoft",
    "openai": "OpenAI",
    "zai-org": "Z.ai",
    "Wan-AI": "Alibaba Wan",
    "Tongyi-MAI": "Alibaba Wan",
    "autotrust": "AutoTrust",
    "perplexity-ai": "Perplexity",
    "ggml-org": "llama.cpp",
    "ggerganov": "llama.cpp",
    "ollama": "Ollama",
    "Comfy-Org": "ComfyUI",
    "vllm-project": "vLLM",
    "sgl-project": "SGLang",
    "lmsysorg": "SGLang",
    "open-webui": "Open WebUI",
    "unslothai": "Unsloth",
    "unsloth": "Unsloth",
    "bartowski": "bartowski",
    "XiaomiMiMo": "Xiaomi MiMo",
    "Nanbeige": "Nanbeige",
    "fdtn-ai": "Foundation Sec",
    "PaddlePaddle": "PaddlePaddle",
    "llamaindex": "LlamaIndex",
    "allenai": "Allen AI",
    "BAAI": "BAAI",
    "nomic-ai": "Nomic",
    "hexgrad": "hexgrad",
    "openbmb": "OpenBMB",
    "ACE-Music": "ACE Music",
    "OpenMOSS-Team": "OpenMOSS",
    "Lightricks": "Lightricks",
    "MiniMaxAI": "MiniMax",
    "tencent": "Tencent",
    "kijai": "kijai",
    "Kosinkadink": "Video Helper Suite",
    "city96": "city96",
    "anomalyco": "OpenCode",
    "Aider-AI": "Aider",
    "cline": "Cline",
    "RooCodeInc": "Roo Code",
    "continuedev": "Continue",
    "Kilo-Org": "Kilo Code",
    "OpenHands": "OpenHands",
    "aaif-goose": "goose",
    "nokia-applied-research": "Nokia",
    "Contrastive-LM": "CLM",
    "feder-cr": "jevos",
    "hiyouga": "LLaMA-Factory",
    "kiwix": "Kiwix",
    "ip7z": "7-Zip",
    "Kitware": "CMake",
    "git-for-windows": "Git",
    "SC117": "SC117",
}

LLM_MAKERS = ["Qwen", "DeepSeek", "Google Gemma", "Mistral", "Moonshot Kimi", "OpenAI", "Z.ai", "Microsoft", "Meta Llama", "Xiaomi MiMo", "Nanbeige"]
IMAGE_MAKERS = ["Black Forest Labs", "Qwen", "Alibaba Wan", "NVIDIA", "Lightricks", "MiniMax", "Tencent", "OpenMOSS", "ACE Music"]
LLM_RUNTIMES = {"llama.cpp", "Ollama", "vLLM", "SGLang", "Open WebUI", "LM Studio", "Unsloth", "LLaMA-Factory"}
IMAGE_RUNTIMES = {"ComfyUI", "kijai", "Video Helper Suite", "city96", "Lightricks"}


def repo_org(src: str) -> str:
    text = src or ""
    if "github.com/" in text:
        parts = text.split("github.com/", 1)[1].split("/")
        return parts[0] if parts else ""
    if text.startswith("http"):
        return ""
    if "/" in text:
        return text.split("/", 1)[0]
    return ""


def model_family(name: str, maker: str) -> str:
    lower = (name or "").lower()
    rules = [
        ("qwen4", "Qwen4"),
        ("qwen3", "Qwen3"),
        ("qwen-image", "Qwen-Image"),
        ("qwen image", "Qwen-Image"),
        ("deepseek v4", "DeepSeek V4"),
        ("deepseek-v4", "DeepSeek V4"),
        ("gemma 4", "Gemma 4"),
        ("gpt-oss", "gpt-oss"),
        ("glm-5", "GLM-5"),
        ("kimi", "Kimi K3"),
        ("flux", "FLUX.2"),
        ("z-image", "Z-Image"),
        ("wan 2.2", "Wan 2.2"),
        ("ltx-2", "LTX-2.5"),
        ("minimax", "MiniMax H3"),
        ("hunyuan", "HunyuanVideo"),
        ("whisper", "Whisper"),
        ("mimo", "MiMo"),
        ("devstral", "Devstral"),
        ("nanbeige", "Nanbeige"),
        ("foundation-sec", "Foundation-Sec"),
        ("pplx-decider", "pplx-decider"),
        ("autotrust", "AutoTrust Decider"),
        ("gev-26", "GEV-26B"),
        ("bge-", "bge"),
        ("paddleocr", "PaddleOCR"),
        ("ocria", "OCRia"),
        ("olmocr", "olmOCR"),
        ("llama.cpp", "llama.cpp"),
        ("ollama", "Ollama"),
        ("comfyui", "ComfyUI"),
        ("vllm", "vLLM"),
        ("sglang", "SGLang"),
    ]
    for needle, family in rules:
        if needle in lower:
            return family
    return maker or "Other"


def assign_section(item: dict, category: str, maker: str) -> str:
    name = (item.get("name") or "").lower()
    if item.get("custom") and category == "custom":
        return "custom"
    if item.get("suite") == 3 or "decider" in name or "foundation-sec" in name or maker in {"AutoTrust", "Perplexity", "Foundation Sec"}:
        return "decision_models"
    if category in {"encoders_vaes", "config_files"}:
        return "configs_companions"
    if category == "knowledge_datasets":
        return "knowledge"
    if category == "installers_tools":
        return "installers"
    if category in {"harness_runtime", "interface_ui"}:
        return "projects_harnesses"
    return "open_weight_models"


def assign_taxonomy(item: dict) -> dict:
    """Maker, model family, related links, and hierarchy section."""
    category = item.get("category") or assign_category(item)
    org = repo_org(item.get("src") or "")
    maker = ORG_MAKER.get(org) or ORG_MAKER.get(org.lower()) or ""
    name = item.get("name") or ""
    if not maker:
        if "lm studio" in name.lower():
            maker = "LM Studio"
        elif "nvidia" in name.lower():
            maker = "NVIDIA"
        elif name.lower().startswith("python"):
            maker = "Python"
        elif "visual studio" in name.lower():
            maker = "Microsoft"
        elif "kiwix" in name.lower() or "wikipedia" in name.lower() or "devdocs" in name.lower() or "mdn" in name.lower() or "stack overflow" in name.lower() or "stack exchange" in name.lower():
            maker = "Kiwix"
        else:
            maker = "Other"
    family = model_family(name, maker)
    related = [maker]
    related_models = [family] if family and family != maker else []
    lower = name.lower()
    if "qwen" in lower and maker != "Qwen":
        related.append("Qwen")
    if "flux" in lower:
        related.append("Black Forest Labs")
        if "FLUX.2" not in related_models:
            related_models.append("FLUX.2")
    if "z-image" in lower or "z_image" in lower:
        related.append("Alibaba Wan")
        related_models.append("Z-Image")
    if maker in LLM_RUNTIMES or (item.get("method") in {"git", "docker"} and maker in {"OpenCode", "Aider", "Cline", "Roo Code", "Continue", "Kilo Code", "OpenHands", "goose", "Qwen"}):
        related.extend(LLM_MAKERS)
    if maker in IMAGE_RUNTIMES or "comfyui" in lower:
        related.extend(IMAGE_MAKERS)
    # Stable unique order.
    seen = []
    for value in related:
        if value and value not in seen:
            seen.append(value)
    models = []
    for value in related_models:
        if value and value not in models:
            models.append(value)
    section = assign_section(item, category, maker)
    return {
        "maker": maker,
        "model_family": family,
        "related_makers": seen,
        "related_models": models,
        "section": section,
    }


def matches_maker(item: dict, maker: str) -> bool:
    if not maker or maker in {"all", ""}:
        return True
    names = [item.get("maker") or ""] + list(item.get("related_makers") or [])
    return maker in names


def suggest_category(info: dict) -> str:
    """Best bucket for a freshly inspected repo or URL."""
    url = (info.get("download_url") or info.get("page_url") or info.get("src") or "").lower()
    name = (info.get("name") or "").lower()
    note = (info.get("note") or "").lower()
    if url.endswith((".json", ".yaml", ".yml", ".toml")):
        return "config_files"
    kind = info.get("kind") or ""
    method = info.get("method") or ""
    if kind == "hf" or method.startswith("hf"):
        if "vae" in name or "text encoder" in name or "encoder" in name:
            return "encoders_vaes"
        return "open_weight_model"
    if kind == "git" or method == "git":
        blob = f"{name} {note}"
        if any(word in blob for word in ("ui", "webui", "frontend", "desktop")):
            return "interface_ui"
        return "harness_runtime"
    if url.endswith((".gguf", ".safetensors", ".bin", ".pt")):
        return "open_weight_model"
    if "download.kiwix.org" in url or url.endswith(".zim"):
        return "knowledge_datasets"
    return "installers_tools"
