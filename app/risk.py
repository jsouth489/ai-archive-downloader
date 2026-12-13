"""Plain labels for what a download can do to the computer that loads it, and what its license allows.

Pickle-format files (.bin, .pt, .pth, .ckpt, .pkl, .joblib, .dill, and NumPy .npy or .npz that
hold Python objects) can run code when a program loads them. Keras files (.keras, .h5) can carry
Lambda layers that run code. Safetensors, GGUF and ONNX hold data only. A repo whose config names
its own Python classes (auto_map) or ships modeling_*.py files runs that code when loaded with
trust_remote_code. Licenses are sorted into open, restricted
(non-commercial or research only) and custom terms that need reading.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

PICKLE_EXT = frozenset({".bin", ".pt", ".pth", ".ckpt", ".pkl", ".pickle", ".joblib", ".dill", ".npy", ".npz"})
# Only a pickle stream belongs in these, so one the scanner cannot read is not cleared.
STRICT_PICKLE_EXT = (".pkl", ".pickle", ".joblib", ".dill")
DATA_EXT = {".safetensors": "safetensors", ".gguf": "gguf", ".onnx": "onnx"}
# Keras saves Lambda layers as Python bytecode, which runs when the model loads.
KERAS_EXT = frozenset({".keras", ".h5", ".hdf5"})
MODEL_METHODS = frozenset({"hf_snapshot", "hf_files"})
SKIP_DIRS = frozenset({".git", ".cache", "__pycache__"})
MAX_SCAN_FILES = 50_000
OPEN_LICENSES = ("apache", "mit", "bsd", "gpl", "lgpl", "mpl", "psf", "cc0", "cc-by-4", "cc by 4", "cc-by-sa", "cc by-sa", "unlicense", "isc", "zlib")
RESTRICTED_HINTS = ("non-commercial", "noncommercial", "cc-by-nc", "cc by-nc", "research only", "research-only", "no commercial")
# Labels added once app.pickle_scan has read the downloaded pickle files.
SCAN_LABELS = {"clean": "pickle_scanned_clean", "suspicious": "pickle_suspicious", "dangerous": "pickle_dangerous", "error": "pickle_unreadable"}
CUSTOM_HINTS = ("community license", "eula", "proprietary", "custom", "microsoft", "mixed", "open webui", "llama", "gemma", "openrail")


def format_of(name: str) -> str:
    suffix = Path(name.lower()).suffix
    if suffix in DATA_EXT:
        return DATA_EXT[suffix]
    if suffix in PICKLE_EXT:
        return "pickle"
    if suffix in KERAS_EXT:
        return "keras"
    return "other"


def is_remote_code_file(name: str) -> bool:
    """A Python file a transformers repo loads with trust_remote_code."""
    leaf = name.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return leaf.endswith(".py") and leaf.startswith(("modeling_", "configuration_", "tokenization_", "processing_", "image_processing_"))


CONFIG_NAMES = frozenset({"config.json", "tokenizer_config.json", "preprocessor_config.json", "processor_config.json"})


def _has_auto_map(path: Path) -> bool:
    import json

    try:
        with open(path, encoding="utf-8") as handle:
            data = json.loads(handle.read(2_000_000))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and bool(data.get("auto_map"))


def license_kind(text: str) -> str:
    lower = (text or "").strip().lower()
    if not lower or lower in {"unknown", "n/a"}:
        return "unknown"
    if any(hint in lower for hint in RESTRICTED_HINTS):
        return "restricted"
    if any(hint in lower for hint in CUSTOM_HINTS):
        return "custom"
    if any(lower.startswith(name) or f"({name}" in lower for name in OPEN_LICENSES):
        return "open"
    return "custom"


def predicted_formats(item: dict) -> set[str] | None:
    """Formats the download should contain, or None when the catalog cannot tell (a whole repo)."""
    method = item.get("method") or ""
    patterns = list(item.get("include") or [])
    if method in MODEL_METHODS:
        if not patterns:
            return None
        found = set()
        for pattern in patterns:
            leaf = pattern.replace("\\", "/").rsplit("/", 1)[-1]
            if leaf.endswith("*") or "." not in leaf:
                return None  # a wildcard such as *Q4_K_M* can match any format
            found.add(format_of(leaf))
        return found
    if method == "http":
        url = str(item.get("download_url") or item.get("src") or "")
        return {format_of(urlsplit(url).path)}
    return set()


def scan_formats(root: str | os.PathLike | None) -> dict[str, int] | None:
    """Count local files by format. Returns None when the folder or file is missing."""
    if not root:
        return None
    path = Path(root)
    if path.is_file():
        return {format_of(path.name): 1}
    if not path.is_dir():
        return None
    counts: dict[str, int] = {}
    seen = 0
    for _current, dirs, files in os.walk(path):
        dirs[:] = [name for name in dirs if name not in SKIP_DIRS]
        for name in files:
            kind = format_of(name)
            counts[kind] = counts.get(kind, 0) + 1
            # Code the repo runs when loaded with trust_remote_code: its own .py files, or a config auto_map.
            if is_remote_code_file(name) or (name in CONFIG_NAMES and _has_auto_map(Path(_current) / name)):
                counts["remote_code"] = counts.get("remote_code", 0) + 1
            seen += 1
            if seen >= MAX_SCAN_FILES:
                return counts
    return counts


def item_risk(item: dict, record: dict | None = None) -> dict:
    local = (record or {}).get("local_formats")
    if isinstance(local, dict):
        formats = sorted(kind for kind, count in local.items() if count and kind not in {"other", "remote_code"})
        pickle = bool(local.get("pickle"))
        source = "local"
    else:
        predicted = predicted_formats(item)
        if predicted is None:
            formats, pickle, source = [], None, "unknown"
        else:
            formats = sorted(kind for kind in predicted if kind != "other")
            pickle = "pickle" in predicted
            source = "catalog"
    kind = license_kind(item.get("license") or "")
    scan = str((record or {}).get("pickle_scan") or "")
    labels = []
    if pickle:
        labels.append("pickle")
    elif pickle is None:
        labels.append("pickle_unknown")
    if scan in SCAN_LABELS:
        labels.append(SCAN_LABELS[scan])
    if "keras" in formats:
        labels.append("keras_code")
    remote = bool(isinstance(local, dict) and local.get("remote_code")) or bool(item.get("trust_remote_code"))
    if remote:
        labels.append("remote_code")
    if item.get("gated"):
        labels.append("gated")
    if kind in {"restricted", "custom"}:
        labels.append("license_" + kind)
    return {
        "pickle": pickle,
        "formats": formats,
        "source": source,
        "gated": bool(item.get("gated")),
        "license_kind": kind,
        "labels": labels,
        "pickle_scan": scan,
        "pickle_scan_detail": str((record or {}).get("pickle_scan_detail") or ""),
        "remote_code": remote,
    }


def matches(risk: dict, wanted: str) -> bool:
    if wanted in {"", "all"}:
        return True
    if wanted == "safe_formats":
        return risk["pickle"] is False and bool(risk["formats"]) and "keras" not in risk["formats"] and not risk.get("remote_code")
    if wanted == "open_license":
        return risk["license_kind"] == "open"
    if wanted == "pickle_cleared":
        # No pickle files, or every pickle file scanned clean.
        return risk["pickle"] is False or risk.get("pickle_scan") == "clean"
    return wanted in risk["labels"]


def pickle_warning(names: list[str]) -> str:
    return (
        "These items include pickle-format files (.bin, .pt, .ckpt, .pkl, .joblib, .npy), which can run code when a program loads them. "
        "Load them only with tools you trust, or use a safetensors or GGUF copy: " + ", ".join(names[:5])
    )
