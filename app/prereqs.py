"""Startup checks for hf, git, curl, and Hugging Face login."""

from __future__ import annotations

import shutil
import subprocess
import threading
import time


class TokenStore:
    """Process memory, plus an optional saved copy on this computer (never on the archive)."""

    def __init__(self, vault=None) -> None:
        self._token: str | None = None
        self._lock = threading.Lock()
        self.vault = vault
        if vault is not None:
            self._token = vault.load()

    def set(self, token: str | None, remember: bool = False) -> None:
        with self._lock:
            cleaned = (token or "").strip()
            self._token = cleaned or None
            if self.vault is None:
                return
            if remember and self._token:
                self.vault.save(self._token)
            else:
                self.vault.forget()

    def get(self) -> str | None:
        with self._lock:
            return self._token

    def clear(self) -> None:
        self.set(None)

    def is_set(self) -> bool:
        return self.get() is not None

    def remembered(self) -> bool:
        return bool(self.vault is not None and self.vault.exists())


# Known-good ranges. Raise them after testing a new release, so a broken upstream release cannot break installs.
HF_PACKAGES = ("huggingface_hub[cli]>=2.7,<3", "hf_xet>=1.8,<2")
HF_FIX = "python -m pip install -U " + " ".join(f'"{name}"' for name in HF_PACKAGES)
GIT_FIX = "winget install --id Git.Git -e"
CURL_FIX = "curl ships with Windows 11. If it is missing: winget install curl"
LOGIN_FIX = "hf auth login"
DOCKER_FIX = "Install Docker Desktop if you want the optional image packs."
GIT_LFS_FIX = "Git for Windows includes Git LFS. Elsewhere: brew install git-lfs, or apt install git-lfs. Then run git lfs install once."
PAR2_FIX = "Optional, for repair files: brew install par2, or apt install par2. On Windows, put par2.exe from par2cmdline on your PATH."
ARIA2_FIX = "Optional, for the aria2 download engine: winget install aria2.aria2, brew install aria2, or apt install aria2"


class PrereqChecker:
    def __init__(self, tokens: TokenStore, runner=None):
        self.tokens = tokens
        self.runner = runner
        self._cache: dict | None = None
        self._cache_at = 0.0
        self._login_cache: dict | None = None
        self._login_at = 0.0

    def check(self, force: bool = False) -> dict:
        now = time.monotonic()
        if self._cache is None or force or now - self._cache_at > 15:
            self._cache = {
                "hf": self._tool("hf", HF_FIX),
                "git": self._tool("git", GIT_FIX),
                # Only repos that store files with Git LFS need it, and those fail without it.
                "git_lfs": {**self._tool("git-lfs", GIT_LFS_FIX), "optional": True},
                "curl": self._tool("curl", CURL_FIX),
                "docker": {**self._tool("docker", DOCKER_FIX), "optional": True},
                "aria2": {**self._tool("aria2c", ARIA2_FIX), "optional": True},
                "par2": {**self._tool("par2", PAR2_FIX), "optional": True},
            }
            self._cache_at = now
        result = dict(self._cache)
        result["hf_login"] = self._login(result["hf"]["ok"])
        return result

    def install_hf(self) -> dict:
        from app.util import pip_command

        try:
            argv = pip_command("install", "-U", *HF_PACKAGES)
        except RuntimeError as exc:
            return {"ok": False, "command": "", "output": str(exc)}
        code, out, err = self._run(argv)
        self.invalidate()
        return {"ok": code == 0, "command": " ".join(argv), "output": (out + "\n" + err).strip()}

    def _tool(self, name: str, fix: str) -> dict:
        if name == "hf":
            from app.installers import find_hf_binary

            path = find_hf_binary()
        else:
            path = shutil.which(name) or shutil.which(name + ".exe")
        return {"ok": bool(path), "path": path, "fix": fix, "optional": False}

    def _login(self, hf_installed: bool) -> dict:
        if self.tokens.is_set():
            return {
                "ok": True,
                "detail": "A token is set for this app session. It stays in memory only.",
                "fix": LOGIN_FIX,
            }
        now = time.monotonic()
        if self._login_cache is not None and now - self._login_at < 15:
            return self._login_cache
        if not hf_installed:
            result = {"ok": False, "detail": "Install the Hugging Face CLI, then run hf auth login.", "fix": LOGIN_FIX}
        else:
            code, out, err = self._run(["hf", "auth", "whoami"])
            text = (out or "") + (err or "")
            if code == 0 and text.strip() and "not logged" not in text.lower():
                result = {"ok": True, "detail": "Hugging Face CLI is logged in.", "fix": LOGIN_FIX}
            else:
                result = {
                    "ok": False,
                    "detail": "Not logged in. Gated repos such as LTX-2.5 need this.",
                    "fix": LOGIN_FIX,
                }
        self._login_cache = result
        self._login_at = now
        return result

    def invalidate(self) -> None:
        self._cache = None
        self._login_cache = None

    def _run(self, argv: list[str]) -> tuple[int, str, str]:
        if self.runner:
            result = self.runner(argv)
            return int(result[0]), str(result[1]), str(result[2] if len(result) > 2 else "")
        try:
            completed = subprocess.run(argv, capture_output=True, text=True, timeout=300)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, "", str(exc)
        return completed.returncode, completed.stdout or "", completed.stderr or ""
