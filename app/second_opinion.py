"""A second, independent check of a Hugging Face download using the hf tool's own verifier.

Our own check compares local SHA-256 digests with the file listing from the Hub API. The
``hf cache verify`` command does the same job with different code, so when the two
disagree the download deserves a closer look. A disagreement is shown as a warning and
never deletes or re-downloads anything on its own.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from app.downloaders import safe_arg
from app.paths import join_path

TIMEOUT_SECONDS = 6 * 60 * 60
_UNAVAILABLE_HINTS = ("no such command", "invalid choice", "unrecognized arguments", "unknown command", "no such option")
_MISMATCH_HINTS = ("mismatch", "corrupt", "does not match", "doesn't match", "checksum failed", "invalid checksum")
STATUSES = ("ok", "mismatch", "unavailable", "skipped", "error")


def applies_to(item: dict) -> bool:
    src = str(item.get("src") or "")
    return (item.get("method") or "") in {"hf_snapshot", "hf_files"} and "/" in src and not src.startswith("http")


def verify_argv(item: dict, base_dir: str) -> list[str]:
    dest = join_path(base_dir, item.get("relpath") or item["id"])
    argv = ["hf", "cache", "verify", safe_arg(item.get("src"), "repo id"), "--local-dir", dest]
    revision = str(item.get("pinned_revision") or item.get("resolved_revision") or "").strip()
    if revision:
        argv.extend(["--revision", safe_arg(revision, "revision")])
    return argv


class SubprocessVerifyRunner:
    """Runs a command and returns (exit code, combined output). Raises FileNotFoundError if missing."""

    def run(self, argv: list[str], env: dict, timeout: float) -> tuple[int, str]:
        done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603
        return done.returncode, (done.stdout or "") + (done.stderr or "")


def _short(text: str, limit: int = 600) -> str:
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    joined = " | ".join(lines[-6:])
    return joined[-limit:]


def classify(code: int, output: str) -> str:
    lowered = (output or "").lower()
    if code == 0:
        return "ok"
    if any(hint in lowered for hint in _UNAVAILABLE_HINTS):
        return "unavailable"
    if any(hint in lowered for hint in _MISMATCH_HINTS):
        return "mismatch"
    return "error"


def run_second_opinion(item: dict, base_dir: str, token: str | None = None, runner=None) -> dict | None:
    """Return {"status", "detail"} for Hugging Face items, or None when the check does not apply."""
    if not applies_to(item):
        return None
    root = Path(join_path(base_dir, item.get("relpath") or item["id"]))
    if not root.is_dir():
        return {"status": "skipped", "detail": "The download folder is missing."}
    try:
        argv = verify_argv(item, base_dir)
    except ValueError as exc:
        return {"status": "error", "detail": str(exc)}
    env = os.environ.copy()
    env.pop("HF_HUB_OFFLINE", None)
    if token:
        # The token goes in the environment so it never shows in a process list.
        env["HF_TOKEN"] = token
    runner = runner or SubprocessVerifyRunner()
    try:
        code, output = runner.run(argv, env, TIMEOUT_SECONDS)
    except FileNotFoundError:
        return {"status": "unavailable", "detail": "The hf command is not installed, so the second check was skipped."}
    except subprocess.TimeoutExpired:
        return {"status": "error", "detail": "The hf verifier took too long and was stopped."}
    except OSError as exc:
        return {"status": "error", "detail": str(exc)}
    status = classify(code, output)
    if status == "unavailable":
        detail = "This version of the hf tool has no cache verify command. Update huggingface_hub to use the second check."
    elif status == "ok":
        detail = "hf cache verify agrees with the download."
    else:
        detail = _short(output) or f"hf cache verify exited with code {code}."
    return {"status": status, "detail": detail}


def disagrees(checksum_status: str, second: str) -> bool:
    """True when one check passed and the other found a bad file."""
    return (checksum_status == "verified" and second == "mismatch") or (checksum_status == "mismatch" and second == "ok")
