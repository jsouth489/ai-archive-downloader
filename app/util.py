"""Small shared helpers."""

from __future__ import annotations

import json
import os
from pathlib import Path


def atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path) -> dict | None:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def license_group(lic: str) -> str:
    text = (lic or "").strip()
    lower = text.lower()
    if lower.startswith("apache"):
        return "Apache-2.0"
    if lower.startswith("mit"):
        return "MIT"
    if "gpl-3" in lower:
        return "GPL-3.0"
    if "gpl-2" in lower:
        return "GPL-2.0"
    if "lgpl" in lower:
        return "LGPL"
    if "cc-by-4" in lower:
        return "CC-BY-4.0"
    if "cc by-sa" in lower or "cc-by-sa" in lower:
        return "CC-BY-SA"
    if "bsd" in lower:
        return "BSD"
    if lower.startswith("psf"):
        return "PSF"
    if "nvidia" in lower:
        return "NVIDIA EULA"
    if "microsoft" in lower:
        return "Microsoft"
    if "proprietary" in lower:
        return "Proprietary"
    if lower.startswith("mixed"):
        return "Mixed"
    if "open webui" in lower:
        return "Open WebUI"
    if lower.startswith("custom") or "community" in lower or "ocria" in lower or lower == "other":
        return "Custom"
    return "Other"


def format_gb(gb: float) -> str:
    value = float(gb or 0)
    if value >= 1000:
        return f"{value / 1000:.2f} TB"
    if value >= 10:
        return f"{value:.0f} GB"
    if value >= 1:
        return f"{value:.1f} GB"
    if value <= 0:
        return "0 MB"
    return f"{max(1, round(value * 1024))} MB"


def redact(text: str, secret: str | None) -> str:
    if not text:
        return text
    if secret and secret in text:
        return text.replace(secret, "***")
    return text


def is_transient_error(message: str) -> bool:
    text = (message or "").lower()
    permanent = (
        "401",
        "403",
        "404",
        "gated",
        "not found",
        "access denied",
        "repository not found",
        "invalid repo",
        "permission denied",
    )
    if any(part in text for part in permanent):
        return False
    transient = (
        "timed out",
        "timeout",
        "connection reset",
        "connection aborted",
        "temporarily",
        "503",
        "502",
        "429",
        "unreachable",
        "broken pipe",
        "input/output",
        "smb",
        "network",
        "disconnected",
        "500",
        "504",
        "connection",
        "ssl",
        "eof",
        "incomplete",
    )
    if any(part in text for part in transient):
        return True
    # Unknown errors are not retried automatically, so a bad repo id or a full disk
    # fails once with its message instead of looping through every retry.
    return False


def backoff_seconds(attempt: int, base: float, cap: float) -> float:
    attempt = max(1, int(attempt))
    return min(float(cap), float(base) * (2 ** (attempt - 1)))
