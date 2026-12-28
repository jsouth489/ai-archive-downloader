"""Hugging Face downloads through the bundled huggingface_hub library.

The packaged Windows app has no system Python and no hf command. This module
uses the library that ships with the app, so a snapshot or a file list can
download without installing anything else.
"""

from __future__ import annotations

import threading
from fnmatch import fnmatch
from pathlib import Path

from app.downloaders import Control, DownloadSpec, Handle, Progress
from app.paths import join_path, long_path
from app.util import is_transient_error, repo_type_of


def huggingface_hub_ready() -> bool:
    try:
        import huggingface_hub  # noqa: F401
    except Exception:  # noqa: BLE001 - a broken install is the same as missing
        return False
    return True


class HfHubHandle(Handle):
    """Download one Hugging Face repo into spec.dest on a worker thread."""

    def __init__(self, spec: DownloadSpec, token: str | None):
        self.spec = spec
        self.token = token
        self.control = Control()
        self.progress = Progress(bytes_total=spec.bytes_total or None, logs=[f"Hugging Face library download for {spec.label}"])
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def poll(self) -> Progress:
        if not self.progress.finished and not self.progress.failed:
            self.progress.bytes_done = _measure(self.spec.dest)
        return self.progress

    def pause(self) -> None:
        self.control.pause.set()

    def cancel(self) -> None:
        self.control.cancel.set()

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)

    def _run(self) -> None:
        try:
            self._download()
        except Exception as exc:  # noqa: BLE001
            self.progress.failed = True
            self.progress.error = str(exc)
            self.progress.transient = is_transient_error(str(exc)) or isinstance(exc, OSError)
            self.progress.logs.append(str(exc))

    def _download(self) -> None:
        if not huggingface_hub_ready():
            raise RuntimeError(
                "The Hugging Face downloader is not available in this install. "
                "Turn on Automatically resolve Hugging Face CLI / downloader, then try again."
            )
        from huggingface_hub import HfApi, hf_hub_download

        repo = self.spec.repo_id or ""
        repo_type = self.spec.repo_type or repo_type_of({"src": repo, "kind": "hf"})
        api = HfApi(token=self.token)
        revision = self.spec.revision or "main"
        names = api.list_repo_files(repo_id=repo, repo_type=repo_type, revision=revision)
        wanted = [name for name in names if _keep(name, self.spec.include, self.spec.exclude)]
        if not wanted:
            raise RuntimeError(f"Hugging Face listed no files to download for {repo}.")
        dest = Path(long_path(self.spec.dest))
        dest.mkdir(parents=True, exist_ok=True)
        self.progress.logs.append(f"{len(wanted)} file(s) to fetch from {repo}")
        for name in wanted:
            if self.control.cancel.is_set():
                self.progress.cancelled = True
                return
            if self.control.pause.is_set():
                self.progress.paused = True
                return
            self.progress.logs.append(f"GET {name}")
            hf_hub_download(
                repo_id=repo,
                filename=name,
                repo_type=repo_type,
                revision=revision,
                local_dir=str(dest),
                token=self.token,
            )
            self.progress.bytes_done = _measure(self.spec.dest)
        self.progress.bytes_done = _measure(self.spec.dest)
        self.progress.finished = True
        self.progress.logs.append("finished")


def _keep(path: str, include: list[str], exclude: list[str]) -> bool:
    name = Path(path).name
    if include and not any(fnmatch(path, pattern) or fnmatch(name, pattern) for pattern in include):
        return False
    if exclude and any(fnmatch(path, pattern) or fnmatch(name, pattern) for pattern in exclude):
        return False
    return True


def _measure(dest: str) -> int:
    root = Path(join_path(dest, ""))
    if not root.exists():
        return 0
    total = 0
    if root.is_file():
        return root.stat().st_size
    for current in root.rglob("*"):
        try:
            if current.is_file() and not current.is_symlink():
                total += current.stat().st_size
        except OSError:
            continue
    return total
