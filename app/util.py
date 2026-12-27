"""Small shared helpers."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path


def atomic_write_json(path: Path, payload: dict) -> None:
    """Write to a temporary file, flush it to the disk, then rename it over the old copy.

    The flush matters on a NAS share or a USB drive: without it a power cut can leave the
    renamed file empty or short even though the rename itself went through.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        try:
            os.fsync(handle.fileno())
        except OSError:
            pass  # some shares refuse fsync; the rename below is still atomic
    os.replace(tmp, path)


def read_json(path: Path) -> dict | None:
    """The file's JSON, or None when there is no such file. Any other read error is raised.

    Path.exists() is not used here: newer Python versions answer False for every OS error, so a
    share that dropped for a moment would look like a file that was never written.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return None
    return json.loads(text)


REPO_TYPES = ("model", "dataset", "space")
_HF_API_ROOT = {"model": "models", "dataset": "datasets", "space": "spaces"}


def repo_type_of(item: dict) -> str:
    """Hugging Face repo type of an item. Absent means model."""
    value = str(item.get("repo_type") or "model")
    return value if value in REPO_TYPES else "model"


def hf_api_root(item: dict) -> str:
    """The Hugging Face API path segment for this item: models, datasets or spaces."""
    return _HF_API_ROOT[repo_type_of(item)]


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


NO_PYTHON = (
    "This needs Python with pip, and none was found. Install Python from python.org "
    "(tick Add to PATH), then try again."
)


def python_command(which=None, frozen: bool | None = None, executable: str | None = None) -> list[str] | None:
    """Return the argv prefix that runs a real Python, or None.

    In a packaged app (PyInstaller), sys.executable is the app itself, so running
    "sys.executable -m pip" would start a second copy of the app. There we look for
    a Python on PATH instead.
    """
    which = which or shutil.which
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    executable = sys.executable if executable is None else executable
    if not frozen and executable:
        return [executable]
    launcher = which("py") or which("py.exe")
    if launcher:
        return [launcher, "-3"]
    for name in ("python3", "python", "python.exe"):
        found = which(name)
        if found:
            return [found]
    return None


def pip_command(*args: str, which=None, frozen: bool | None = None, executable: str | None = None) -> list[str]:
    """Return a full pip argv, or raise RuntimeError with a plain fix when no Python exists."""
    base = python_command(which=which, frozen=frozen, executable=executable)
    if base is None:
        raise RuntimeError(NO_PYTHON)
    return [*base, "-m", "pip", *args]
