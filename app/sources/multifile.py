"""Download a list of files into one folder, one after another, checking each sha256.

ModelScope repos and Ollama models are both a folder of files whose names, sizes and
digests come from the source's API at start time. Each file uses the same resumable
.partial writer as a plain HTTP download, so a retry skips files that already finished.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import replace
from fnmatch import fnmatch
from pathlib import Path
from urllib.request import Request, urlopen

from app.downloaders import Control, DownloadSpec, Handle, Progress, download_http
from app.paths import join_path, long_path
from app.util import is_transient_error

USER_AGENT = "offline-ai-archive/1.0"


class SourceError(Exception):
    def __init__(self, message: str, transient: bool = False):
        super().__init__(message)
        self.transient = transient


def get_json(url: str, headers: dict | None = None, timeout: float = 30.0):
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})})  # noqa: S310 - fixed https hosts
    with urlopen(request, timeout=timeout) as response:  # noqa: S310  # nosec B310 - fixed https hosts
        return json.loads(response.read().decode("utf-8"))


def safe_relative(path: str) -> str:
    """A file path from an API, kept inside the item folder."""
    parts = [part for part in str(path or "").replace("\\", "/").split("/") if part and part != "."]
    if not parts or any(part == ".." or ":" in part for part in parts):
        raise SourceError(f"Refusing a file path outside the item folder: {str(path)[:80]!r}")
    return "/".join(parts)


def selected(files: list[dict], include: list[str], exclude: list[str]) -> list[dict]:
    rows = []
    for row in files:
        path = row["path"]
        if include and not any(fnmatch(path, pattern) for pattern in include):
            continue
        if any(fnmatch(path, pattern) for pattern in exclude):
            continue
        rows.append(row)
    return rows


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class MultiFileHandle(Handle):
    """resolve(spec) returns (files, inline): files are {path, url, size, sha256}, inline is {path: text}."""

    def __init__(self, spec: DownloadSpec, limiter, resolve, fetcher=download_http, label: str = "files"):
        self.spec = spec
        self.limiter = limiter
        self.resolve = resolve
        self.fetcher = fetcher
        self.label = label
        self.control = Control()
        self.progress = Progress(bytes_total=spec.bytes_total or None, logs=[f"Listing {label} for {spec.label}"])
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def pause(self) -> None:
        self.control.pause.set()

    def cancel(self) -> None:
        self.control.cancel.set()

    def poll(self) -> Progress:
        return self.progress

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)

    def _fail(self, message: str, transient: bool) -> None:
        self.progress.failed = True
        self.progress.error = message
        self.progress.transient = transient
        self.progress.logs.append(message)

    def _run(self) -> None:
        try:
            self._download_all()
        except SourceError as exc:
            self._fail(str(exc), exc.transient)
        except Exception as exc:  # noqa: BLE001 - surface any socket or API error to the queue
            self._fail(str(exc), is_transient_error(str(exc)) or isinstance(exc, OSError))

    def _download_all(self) -> None:
        files, inline = self.resolve(self.spec)
        files = selected(files, self.spec.include, self.spec.exclude)
        if not files and not inline:
            raise SourceError(f"The source listed no {self.label} to download.")
        root = Path(long_path(self.spec.dest))
        root.mkdir(parents=True, exist_ok=True)
        total = sum(int(row.get("size") or 0) for row in files)
        self.progress.bytes_total = total or self.progress.bytes_total
        self.progress.logs.append(f"{len(files)} {self.label} to fetch, {total} bytes")
        done = 0
        for row in files:
            if self.control.cancel.is_set():
                self.progress.cancelled = True
                return
            if self.control.pause.is_set():
                self.progress.paused = True
                return
            rel = safe_relative(row["path"])
            dest = join_path(self.spec.dest, rel)
            target = Path(long_path(dest))
            size = int(row.get("size") or 0)
            if target.is_file() and size and target.stat().st_size == size:
                done += size
                self.progress.bytes_done = done
                continue
            sub = Progress(bytes_total=size or None)
            child = replace(self.spec, method="http", dest=dest, is_file=True, url=row["url"], bytes_total=size, include=[], exclude=[])
            self.progress.logs.append(f"GET {rel}")
            self.fetcher(child, self.limiter, self.control, sub)
            self.progress.logs.extend(line for line in sub.logs[-3:] if line)
            if sub.cancelled or sub.paused:
                self.progress.cancelled, self.progress.paused = sub.cancelled, sub.paused
                self.progress.bytes_done = done + sub.bytes_done
                return
            if sub.failed or not sub.finished:
                self.progress.retry_after = sub.retry_after
                raise SourceError(f"{rel}: {sub.error or 'download did not finish'}", bool(sub.transient))
            expected = str(row.get("sha256") or "").lower()
            if expected:
                actual = sha256_file(target)
                if actual != expected:
                    target.unlink(missing_ok=True)  # a fresh download that does not match is never kept
                    raise SourceError(f"{rel}: sha256 {actual[:16]} does not match the published {expected[:16]}. The file was removed.")
            done += size or target.stat().st_size
            self.progress.bytes_done = done
        for rel, text in (inline or {}).items():
            target = Path(long_path(join_path(self.spec.dest, safe_relative(rel))))
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = Path(str(target) + ".partial")
            temp.write_text(text, encoding="utf-8")
            temp.replace(target)
        self.progress.bytes_done = done
        self.progress.finished = True
        self.progress.logs.append("finished")
