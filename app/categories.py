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
    "Kiwix Desktop source",
}

# The catalog refresh moves the version in these names.
COMFYUI_PORTABLE = re.compile(r"ComfyUI v[\w.]+ portable ")


def assign_category(item: dict) -> str:
    """Classify a built-in catalog item. Custom rows keep the saved category."""
    if item.get("custom"):
        chosen = item.get("category") or "custom"
        return chosen if chosen in CATEGORY_IDS else "custom"
    name = item.get("name") or ""
    lower = name.lower()
    if name in INTERFACE_NAMES or COMFYUI_PORTABLE.match(name):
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
    "vllm": "vLLM",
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
    "markmini1234": "ARTEX",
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
    "elder-plinius": "OBLITERATUS",
    "p-e-w": "Heretic",
    "FailSpy": "abliterator",
    "Sumandora": "remove-refusals",
}

# Republishers and plugin authors. Their own tools stay attributed to the project.
# Open weights they host belong to the model maker, not the quantizer.
QUANTIZER_ORGS = {
    "p-e-w",
    "unsloth",
    "unslothai",
    "bartowski",
    "ggml-org",
    "ggerganov",
    "city96",
    "kijai",
    "comfy-org",
    "mradermacher",
    "thebloke",
    "sc117",
    "lmstudio-community",
    "tensorblock",
    "mlx-community",
    "huggingquants",
    "second-state",
    "quantfactory",
}

QUANTIZER_MAKERS = {
    "Unsloth",
    "bartowski",
    "llama.cpp",
    "ComfyUI",
    "city96",
    "kijai",
    "SC117",
    "mradermacher",
    "ggerganov",
    "TheBloke",
}

WEIGHT_CATEGORIES = {"open_weight_model", "encoders_vaes", "config_files"}

# Product line first, then the encoder architecture it may name in parentheses.
MODEL_SIGNATURES = [
    (re.compile(r"qwen[\s._-]*image|qwen_image", re.I), "Qwen", "Qwen-Image"),
    (re.compile(r"flux", re.I), "Black Forest Labs", "FLUX.2"),
    (re.compile(r"z-image|z_image", re.I), "Alibaba Wan", "Z-Image"),
    (re.compile(r"wan[\s._-]*2\.2|wan2\.2", re.I), "Alibaba Wan", "Wan 2.2"),
    (re.compile(r"wan[\s._-]*2\.1|wan2\.1", re.I), "Alibaba Wan", "Wan 2.1"),
    (re.compile(r"ltx[\s._-]*2\.5", re.I), "Lightricks", "LTX-2.5"),
    (re.compile(r"ltx[\s._-]*2(?!\.5)", re.I), "Lightricks", "LTX-2"),
    (re.compile(r"minimax", re.I), "MiniMax", "MiniMax H3"),
    (re.compile(r"hunyuan", re.I), "Tencent", "HunyuanVideo"),
    (re.compile(r"ace[\s._-]*step", re.I), "ACE Music", "ACE-Step"),
    (re.compile(r"ace[\s._-]*music", re.I), "ACE Music", "ACE Music"),
    (re.compile(r"moss[\s._-]*image", re.I), "OpenMOSS", "MOSS-Image"),
    (re.compile(r"qwen[\s._-]*2\.5|qwen2\.5|qwen_2\.5", re.I), "Qwen", "Qwen2.5"),
    (re.compile(r"qwen[\s._-]*3|qwen3|qwen_3", re.I), "Qwen", "Qwen3"),
    (re.compile(r"qwen[\s._-]*4|qwen4|qwen_4", re.I), "Qwen", "Qwen4"),
    (re.compile(r"deepseek[\s._-]*ocr", re.I), "DeepSeek", "DeepSeek-OCR"),
    (re.compile(r"deepseek[\s._-]*r1", re.I), "DeepSeek", "DeepSeek R1"),
    (re.compile(r"deepseek[\s._-]*v3", re.I), "DeepSeek", "DeepSeek V3"),
    (re.compile(r"deepseek[\s._-]*v4", re.I), "DeepSeek", "DeepSeek V4"),
    (re.compile(r"embedding[\s._-]*gemma|embeddinggemma", re.I), "Google Gemma", "EmbeddingGemma"),
    (re.compile(r"gemma[\s._-]*3(?!\d)", re.I), "Google Gemma", "Gemma 3"),
    (re.compile(r"gemma[\s._-]*4(?!\d)", re.I), "Google Gemma", "Gemma 4"),
    (re.compile(r"gpt-oss|gpt oss", re.I), "OpenAI", "gpt-oss"),
    (re.compile(r"whisper", re.I), "OpenAI", "Whisper"),
    (re.compile(r"glm[\s._-]*ocr", re.I), "Z.ai", "GLM-OCR"),
    (re.compile(r"glm[\s._-]*5", re.I), "Z.ai", "GLM-5"),
    (re.compile(r"kimi", re.I), "Moonshot Kimi", "Kimi K3"),
    (re.compile(r"devstral", re.I), "Mistral", "Devstral"),
    (re.compile(r"pixtral", re.I), "Mistral", "Pixtral"),
    (re.compile(r"mistral", re.I), "Mistral", "Mistral"),
    (re.compile(r"llama[\s._-]*4(?!\d)", re.I), "Meta Llama", "Llama 4"),
    (re.compile(r"llama[\s._-]*3(?!\d)", re.I), "Meta Llama", "Llama 3"),
    (re.compile(r"phi[\s._-]*4(?!\d)", re.I), "Microsoft", "Phi-4"),
    (re.compile(r"nanbeige", re.I), "Nanbeige", "Nanbeige"),
    (re.compile(r"mimo", re.I), "Xiaomi MiMo", "MiMo"),
    (re.compile(r"foundation[\s._-]*sec", re.I), "Foundation Sec", "Foundation-Sec"),
    (re.compile(r"pplx[\s._-]*decider", re.I), "Perplexity", "pplx-decider"),
    (re.compile(r"gev[\s._-]*26", re.I), "AutoTrust", "GEV-26B"),
    (re.compile(r"autotrust", re.I), "AutoTrust", "AutoTrust Decider"),
    (re.compile(r"\bbge[\s._-]", re.I), "BAAI", "bge"),
    (re.compile(r"paddleocr", re.I), "PaddlePaddle", "PaddleOCR"),
    (re.compile(r"ocria", re.I), "LlamaIndex", "OCRia"),
    (re.compile(r"olmocr", re.I), "Allen AI", "olmOCR"),
    (re.compile(r"kokoro", re.I), "hexgrad", "Kokoro"),
    (re.compile(r"parakeet", re.I), "NVIDIA", "Parakeet"),
    (re.compile(r"voxcpm", re.I), "OpenBMB", "VoxCPM"),
    (re.compile(r"nomic", re.I), "Nomic", "nomic-embed"),
    # Bases of the suite 11 uncensored builds. Kept last so they never outrank the rows above.
    (re.compile(r"ornith", re.I), "Ornith AI", "Ornith"),
    (re.compile(r"inkling", re.I), "Thinking Machines", "Inkling"),
    (re.compile(r"moonlight", re.I), "Moonshot Kimi", "Moonlight"),
    (re.compile(r"\bhy4\b", re.I), "Tencent", "Hy4"),
    (re.compile(r"feyospace", re.I), "feyospace", "feyospace"),
    (re.compile(r"glm[\s._-]*4(?![\d.])", re.I), "Z.ai", "GLM-4"),
    (re.compile(r"\bgpt[\s._-]*2\b", re.I), "OpenAI", "GPT-2"),
    (re.compile(r"daredevil", re.I), "Meta Llama", "Llama 3"),
    (re.compile(r"hermes", re.I), "Nous Research", "Hermes"),
    (re.compile(r"cyberstrike", re.I), "CyberStrike", "CyberStrike"),
    (re.compile(r"ministral", re.I), "Mistral", "Ministral"),
    (re.compile(r"omnicoder", re.I), "Tesslate", "OmniCoder"),
    (re.compile(r"mero[\s._-]*artemis", re.I), "Mero-Artemis", "Mero-Artemis"),
    (re.compile(r"\bflint\b", re.I), "RecursiveSI", "Flint"),
    (re.compile(r"ternary[\s._-]*bonsai", re.I), "PrismML", "Bonsai"),
    (re.compile(r"\blfm[\s._-]*\d", re.I), "Liquid AI", "LFM"),
    # Suite 12 cyber security models, named for their own projects.
    (re.compile(r"deephat", re.I), "DeepHat", "DeepHat"),
    (re.compile(r"whiterabbitneo[\s._-]*33b", re.I), "WhiteRabbitNeo", "WhiteRabbitNeo"),
    (re.compile(r"cyberpal", re.I), "CyberPal", "CyberPal"),
    (re.compile(r"cyber[\s._-]*prime", re.I), "Cyber Prime", "Cyber Prime"),
    (re.compile(r"lily[\s._-]*cybersecurity", re.I), "Sego Lily Labs", "Lily"),
    (re.compile(r"imperum", re.I), "Imperum", "Imperum"),
    (re.compile(r"bugtrace", re.I), "BugTraceAI", "BugTrace CORE"),
    (re.compile(r"dolphin3[\s._-]*cyber", re.I), "Meta Llama", "Llama 3"),
    (re.compile(r"redcell", re.I), "REDCELL", "REDCELL"),
    (re.compile(r"cyber[\s._-]*frost", re.I), "Blackfrost AI", "CYBER-FROST"),
]

PROJECT_FAMILIES = [
    ("qwen code", "Qwen Code"),
    ("whisper.cpp", "whisper.cpp"),
    ("llama.cpp", "llama.cpp"),
    ("paddleocr toolkit", "PaddleOCR toolkit"),
    ("olmocr toolkit", "olmOCR toolkit"),
    ("ltx", "LTX-2.5"),
    ("wanvideo", "Wan 2.2"),
    ("comfyui", "ComfyUI"),
    ("ollama", "Ollama"),
    ("vllm", "vLLM"),
    ("sglang", "SGLang"),
    ("opencode", "OpenCode"),
    ("aider", "Aider"),
    ("cline", "Cline"),
    ("roo code", "Roo Code"),
    ("continue", "Continue"),
    ("kilo code", "Kilo Code"),
    ("openhands", "OpenHands"),
    ("artex", "ARTEX"),
    ("goose", "goose"),
    ("anyjev", "AnyJev"),
    ("llama-factory", "LLaMA-Factory"),
    ("llamafactory", "LLaMA-Factory"),
    ("open webui", "Open WebUI"),
    ("lm studio", "LM Studio"),
    ("unsloth", "Unsloth"),
    ("paddleocr", "PaddleOCR"),
    ("olmocr", "olmOCR"),
    ("7-zip", "7-Zip"),
    ("cmake", "CMake"),
    ("visual studio", "Visual Studio"),
    ("cuda", "CUDA"),
    ("gpu driver", "NVIDIA driver"),
    ("git for windows", "Git"),
    ("wikipedia", "Wikipedia"),
    ("stack overflow", "Stack Overflow"),
    ("stack exchange", "Stack Exchange"),
    ("devdocs", "DevDocs"),
    ("mdn", "MDN"),
    ("kiwix", "Kiwix"),
    ("python", "Python"),
    ("jev-decision", "jevos"),
    ("jevos", "jevos"),
    ("jev", "jevos"),
    ("clm", "CLM"),
    ("obliteratus", "OBLITERATUS"),
    ("heretic", "Heretic"),
    ("abliterator", "abliterator"),
    ("remove-refusals", "remove-refusals"),
]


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


def _unique(values: list[str]) -> list[str]:
    seen: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.append(value)
    return seen


def org_maker(org: str) -> str:
    if not org:
        return ""
    return ORG_MAKER.get(org) or ORG_MAKER.get(org.lower()) or ""


def signatures(text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for pattern, maker, family in MODEL_SIGNATURES:
        if pattern.search(text or "") and family not in seen:
            seen.add(family)
            found.append((maker, family))
    return found


def model_family(name: str, maker: str) -> str:
    hits = signatures(name)
    if hits:
        return hits[0][1]
    return maker or "Other"


def project_family(name: str, maker: str) -> str:
    lower = (name or "").lower()
    for needle, family in PROJECT_FAMILIES:
        if needle in lower:
            return family
    return maker or "Other"


def project_maker(item: dict) -> str:
    org = repo_org(item.get("src") or "")
    org_l = org.lower()
    name = item.get("name") or ""
    lower = name.lower()
    src = (item.get("src") or "").lower()
    if "open webui" in lower or "open-webui" in src:
        return "Open WebUI"
    if "7-zip" in lower or "7-zip.org" in src:
        return "7-Zip"
    if "lm studio" in lower:
        return "LM Studio"
    if org_l in {"city96", "kijai"} and "comfyui" in lower:
        if re.search(r"wanvideo|wan-video", lower):
            return "Alibaba Wan"
        return "ComfyUI"
    mapped = org_maker(org)
    if mapped:
        return mapped
    if "vllm" in lower or src.startswith("vllm/"):
        return "vLLM"
    if "nvidia" in lower:
        return "NVIDIA"
    if lower.startswith("python"):
        return "Python"
    if "visual studio" in lower:
        return "Microsoft"
    if any(token in lower for token in ("kiwix", "wikipedia", "devdocs", "mdn", "stack overflow", "stack exchange")):
        return "Kiwix"
    if "jev" in lower:
        return "jevos"
    return "Other"


def weight_identity(item: dict) -> tuple[tuple[str, str] | None, list[tuple[str, str]]]:
    """Primary (maker, family) plus other families named in the row itself."""
    name_hits = signatures(item.get("name") or "")
    if name_hits:
        return name_hits[0], name_hits[1:]
    src_hits = signatures(f"{item.get('src') or ''} {item.get('download_url') or ''}")
    if src_hits:
        return src_hits[0], []
    return None, []


def assign_section(item: dict, category: str, maker: str) -> str:
    name = (item.get("name") or "").lower()
    if item.get("custom") and category == "custom":
        return "custom"
    # Suite 3 and decider/decide rows are the decision archive. Foundation-Sec is an
    # open cybersecurity model and stays with the other open weights.
    if item.get("suite") == 3 or re.search(r"decid", name):
        return "decision_models"
    if maker in {"AutoTrust", "Perplexity"} and category == "open_weight_model":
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
    """Maker, model family, companion links, and hierarchy section.

    Quantizer and mirror orgs (Unsloth, bartowski, ggml-org, Comfy-Org, and the
    rest of QUANTIZER_ORGS) do not become the maker of an open weight. The row
    keeps the repo id in ``src``, so text search still finds the quantizer.
    Companion encoders name both the bundle (FLUX.2, Z-Image, Qwen-Image) and
    the encoder family (Qwen3, Qwen2.5). Runtimes are not attached to every
    model maker.
    """
    category = item.get("category") or assign_category(item)
    org_l = repo_org(item.get("src") or "").lower()
    primary, extras = weight_identity(item)
    if category in WEIGHT_CATEGORIES and primary and (org_l in QUANTIZER_ORGS or not org_maker(repo_org(item.get("src") or ""))):
        maker, family = primary
    elif category in WEIGHT_CATEGORIES and primary:
        maker = org_maker(repo_org(item.get("src") or "")) or primary[0]
        family = primary[1]
    else:
        maker = project_maker(item)
        family = project_family(item.get("name") or "", maker)
        extras = []
    if category in WEIGHT_CATEGORIES and org_l in QUANTIZER_ORGS and not primary:
        maker = "Other"
        family = "Other"
        extras = []
    related_makers = _unique([maker] + [extra_maker for extra_maker, _family in extras])
    related_models = _unique([extra_family for _maker, extra_family in extras if extra_family != family])
    section = assign_section(item, category, maker)
    return {
        "maker": maker,
        "model_family": family,
        "related_makers": related_makers,
        "related_models": related_models,
        "section": section,
    }


def matches_maker(item: dict, maker: str) -> bool:
    if not maker or maker in {"all", ""}:
        return True
    names = [item.get("maker") or ""] + list(item.get("related_makers") or [])
    return maker in names


def matches_model(item: dict, model: str) -> bool:
    if not model or model in {"all", ""}:
        return True
    if item.get("model_family") == model:
        return True
    return model in (item.get("related_models") or [])


def matches_section(item: dict, section: str) -> bool:
    if not section or section in {"all", ""}:
        return True
    if section == "custom":
        return bool(item.get("custom")) or item.get("section") == "custom"
    return item.get("section") == section


def search_blob(item: dict) -> str:
    parts = [
        item.get("name"),
        item.get("src"),
        item.get("note"),
        item.get("license"),
        item.get("download_url"),
        item.get("maker"),
        item.get("model_family"),
    ]
    parts.extend(item.get("related_makers") or [])
    parts.extend(item.get("related_models") or [])
    parts.extend(item.get("tags") or [])
    return " ".join(str(part or "") for part in parts).lower()


UNCENSORED = "uncensored"


def is_uncensored(item: dict) -> bool:
    """True for rows tagged uncensored (abliterated or fine-tuned to stop refusing)."""
    return UNCENSORED in (item.get("tags") or [])


def matches_uncensored(item: dict, wanted: str) -> bool:
    """wanted is all (or empty), only, or hide."""
    if wanted in {"", "all", None}:
        return True
    if wanted == "only":
        return is_uncensored(item)
    if wanted == "hide":
        return not is_uncensored(item)
    return True


def suggest_category(info: dict) -> str:
    """Best bucket for a freshly inspected repo or URL."""
    url = (info.get("download_url") or info.get("page_url") or info.get("src") or "").lower()
    name = (info.get("name") or "").lower()
    note = (info.get("note") or "").lower()
    if url.endswith((".json", ".yaml", ".yml", ".toml")):
        return "config_files"
    kind = info.get("kind") or ""
    method = info.get("method") or ""
    if kind == "hf" or method.startswith("hf") or method in {"modelscope", "ollama"}:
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
