"""OS-aware prerequisite install jobs with live logs."""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
import threading
import uuid
from pathlib import Path

from app.prereqs import HF_PACKAGES
from app.util import python_command

INSTALL_TIMEOUT = 300


def detect_environment() -> dict:
    managers = []
    for name in ("brew", "winget", "choco", "scoop", "apt-get", "dnf", "pacman", "pipx", "pip"):
        if shutil.which(name) or (name == "pip" and python_command()):
            if name not in managers:
                managers.append(name)
    if "pip" not in managers:
        managers.append("pip")
    return {
        "os": platform.system(),
        "arch": platform.machine(),
        "managers": managers,
    }


def install_plan(tool: str, env: dict | None = None) -> dict:
    """Return the argv to run and a one-line next action when a GUI or sudo step remains."""
    env = env or detect_environment()
    system = env.get("os") or ""
    managers = set(env.get("managers") or [])
    if tool == "hf":
        from app.hf_download import huggingface_hub_ready

        if huggingface_hub_ready():
            return {
                "argv": [],
                "display": "bundled huggingface_hub",
                "fallback_argv": None,
                "fallback_display": "",
                "next_action": "",
                "library_ok": True,
            }
        base = python_command()
        if base is None:
            plan = {
                "argv": None,
                "display": "",
                "fallback_argv": None,
                "fallback_display": "",
                "next_action": (
                    "Hugging Face downloads need the huggingface_hub library. This packaged app normally includes it. "
                    "Reinstall Offline AI Archive, or install Python from python.org and try again."
                ),
                "library_ok": False,
            }
        else:
            argv = [*base, "-m", "pip", "install", "-U", *HF_PACKAGES]
            plan = {
                "argv": argv,
                "display": " ".join(base) + " -m pip install -U " + " ".join(f'"{name}"' for name in HF_PACKAGES),
                "fallback_argv": None,
                "fallback_display": "",
                "next_action": "",
                "library_ok": False,
            }
        if system == "Darwin" and "brew" in managers:
            plan["fallback_argv"] = ["brew", "install", "huggingface-cli"]
            plan["fallback_display"] = "brew install huggingface-cli"
        return plan
    if tool == "git":
        return _package_plan("git", "Git.Git", system, managers, cask=False)
    if tool == "git_lfs":
        if system == "Windows":
            # Git for Windows ships git-lfs, so installing Git is the supported way to get it.
            return _package_plan("git", "Git.Git", system, managers, cask=False)
        return _package_plan("git-lfs", "", system, managers, cask=False)
    if tool == "curl":
        if system == "Windows":
            return {
                "argv": ["winget", "install", "--id", "cURL.cURL", "-e", "--accept-package-agreements", "--accept-source-agreements"],
                "display": "winget install --id cURL.cURL -e",
                "fallback_argv": None,
                "fallback_display": "",
                "next_action": "curl ships with Windows 11. If winget is missing, install it from the Microsoft Store.",
            }
        return _package_plan("curl", "", system, managers, cask=False)
    if tool == "aria2":
        return _package_plan("aria2", "aria2.aria2", system, managers, cask=False)
    if tool == "par2":
        if system == "Windows":
            return {
                "argv": [],
                "display": "",
                "fallback_argv": None,
                "fallback_display": "",
                "next_action": "Download par2cmdline from its GitHub releases page and put par2.exe on your PATH.",
            }
        return _package_plan("par2", "", system, managers, cask=False)
    if tool == "docker":
        plan = _package_plan("docker", "Docker.DockerDesktop", system, managers, cask=True)
        plan["next_action"] = "Open Docker Desktop once so it can finish its own setup."
        if system == "Linux":
            plan["next_action"] = "If this user cannot use sudo, run the printed apt, dnf, or pacman command in a terminal, then start the docker service."
        return plan
    raise ValueError(f"Unknown prerequisite {tool}")


def _package_plan(package: str, winget_id: str, system: str, managers: set[str], cask: bool) -> dict:
    if system == "Darwin" and "brew" in managers:
        argv = ["brew", "install", "--cask", package] if cask else ["brew", "install", package]
        return {"argv": argv, "display": " ".join(argv), "fallback_argv": None, "fallback_display": "", "next_action": ""}
    if system == "Windows" and "winget" in managers and winget_id:
        argv = ["winget", "install", "--id", winget_id, "-e", "--accept-package-agreements", "--accept-source-agreements"]
        return {"argv": argv, "display": " ".join(argv), "fallback_argv": None, "fallback_display": "", "next_action": ""}
    if system == "Windows" and "choco" in managers:
        argv = ["choco", "install", "-y", package]
        return {"argv": argv, "display": " ".join(argv), "fallback_argv": None, "fallback_display": "", "next_action": ""}
    if system == "Linux" and "apt-get" in managers:
        argv = ["sudo", "-n", "apt-get", "install", "-y", package if package != "docker" else "docker.io"]
        return {
            "argv": argv,
            "display": " ".join(argv),
            "fallback_argv": None,
            "fallback_display": "",
            "next_action": "If sudo asks for a password, run that command in a terminal.",
        }
    if system == "Linux" and "dnf" in managers:
        argv = ["sudo", "-n", "dnf", "install", "-y", package if package != "docker" else "docker"]
        return _sudo_plan(argv)
    if system == "Linux" and "pacman" in managers:
        argv = ["sudo", "-n", "pacman", "-S", "--noconfirm", package]
        return _sudo_plan(argv)
    return {
        "argv": [],
        "display": "",
        "fallback_argv": None,
        "fallback_display": "",
        "next_action": f"No supported package manager was found for {package}. Install it with the command shown for your system in the README.",
    }


class InstallerJobs:
    def __init__(self, runner=None):
        self.runner = runner
        self._lock = threading.Lock()
        self.jobs: dict[str, dict] = {}

    def start(self, tool: str) -> dict:
        plan = install_plan(tool)
        job_id = uuid.uuid4().hex[:12]
        job = {
            "id": job_id,
            "tool": tool,
            "status": "running",
            "command": plan["display"] or plan["next_action"],
            "next_action": plan.get("next_action") or "",
            "log": "",
            "ok": None,
        }
        with self._lock:
            self.jobs[job_id] = job
        if plan.get("library_ok"):
            job["status"] = "finished"
            job["ok"] = True
            job["log"] = "Hugging Face downloads use the huggingface_hub library that ships with this app."
            return dict(job)
        if not plan["argv"]:
            job["status"] = "needs_action"
            job["ok"] = False
            job["log"] = plan["next_action"]
            return dict(job)
        thread = threading.Thread(target=self._run, args=(job, plan), daemon=True)
        thread.start()
        return dict(job)

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            job = self.jobs.get(job_id)
            return dict(job) if job else None

    def _run(self, job: dict, plan: dict) -> None:
        code, output = self._exec(plan["argv"])
        log = output
        if code != 0 and plan.get("fallback_argv"):
            log += f"\nPrimary install exited {code}. Trying {plan['fallback_display']}.\n"
            code, more = self._exec(plan["fallback_argv"])
            log += more
            job["command"] = plan["fallback_display"]
        job["log"] = log.strip()
        job["ok"] = code == 0
        if code == 0:
            job["status"] = "finished"
        elif job.get("next_action"):
            job["status"] = "needs_action"
        else:
            job["status"] = "failed"

    def _exec(self, argv: list[str]) -> tuple[int, str]:
        if self.runner:
            result = self.runner(argv)
            code = int(result[0])
            out = str(result[1] if len(result) > 1 else "")
            err = str(result[2] if len(result) > 2 else "")
            return code, (out + "\n" + err).strip()
        try:
            completed = subprocess.run(argv, capture_output=True, text=True, timeout=INSTALL_TIMEOUT)
        except subprocess.TimeoutExpired as exc:
            return 1, f"Install timed out after {INSTALL_TIMEOUT} seconds.\n{exc}"
        except OSError as exc:
            return 1, str(exc)
        return completed.returncode, ((completed.stdout or "") + "\n" + (completed.stderr or "")).strip()


def find_hf_binary(prefix: Path | None = None, executable: Path | None = None) -> str | None:
    """Locate hf, including the active virtualenv Scripts or bin directory."""
    explicit = prefix is not None or executable is not None
    prefix = prefix or Path(sys.prefix)
    executable = executable or Path(sys.executable)
    candidates = [
        prefix / "bin" / "hf",
        prefix / "Scripts" / "hf.exe",
        prefix / "Scripts" / "hf",
        executable.resolve().parent / "hf",
        executable.resolve().parent / "hf.exe",
    ]
    if explicit:
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    found = shutil.which("hf") or shutil.which("hf.exe")
    if found:
        return found
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def _sudo_plan(argv: list[str]) -> dict:
    return {
        "argv": argv,
        "display": " ".join(argv),
        "fallback_argv": None,
        "fallback_display": "",
        "next_action": "If sudo asks for a password, run that command in a terminal.",
    }
