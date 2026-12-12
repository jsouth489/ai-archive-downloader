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
