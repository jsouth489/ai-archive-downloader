"""Download backends: Hugging Face, git, HTTP (range resume), pip, and Docker.

Tests inject a process runner or the fake downloader. Nothing here enables a shell.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.commands import git_clone_url
from app.throttle import RateLimiter
from app.util import is_transient_error, redact, repo_type_of


@dataclass
class DownloadSpec:
    item_id: str
    method: str
    dest: str
    is_file: bool
    label: str
    bytes_total: int = 0
    repo_id: str | None = None
    url: str | None = None
    include: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    git_url: str | None = None
    packages: list[str] = field(default_factory=list)
    docker_image: str | None = None
    http_engine: str = "python"
    revision: str | None = None
    connections: int = 4
    wheel_python: str = "3.12"
    wheel_platform: str = "win_amd64"
    repo_type: str = "model"
    source: str = ""


@dataclass
class Progress:
    bytes_done: int = 0
    bytes_total: int | None = None
    finished: bool = False
    failed: bool = False
    cancelled: bool = False
    paused: bool = False
    transient: bool | None = None
    error: str | None = None
    logs: list[str] = field(default_factory=list)
    record: dict = field(default_factory=dict)  # extra facts for the item's state record
    retry_after: float = 0.0


class Control:
    def __init__(self) -> None:
        self.pause = threading.Event()
        self.cancel = threading.Event()


def build_spec(item: dict, base_dir: str, settings: dict) -> DownloadSpec:
    from app.paths import join_path

    rel = item.get("relpath") or item["id"]
    dest = join_path(base_dir, rel)
    method = item["method"]
    engine = settings.get("http_engine") or "auto"
    if engine == "auto":
        engine = "curl" if os.name == "nt" and shutil.which("curl") else "python"
    return DownloadSpec(
        item_id=item["id"],
        method=method,
        dest=dest,
        is_file=method in {"http", "docker"},
        label=item.get("name") or item["id"],
        bytes_total=int(item.get("size_bytes_est") or 0),
        repo_id=item.get("src") if method in {"hf_snapshot", "hf_files", "modelscope", "ollama"} else None,
        url=item.get("download_url") or (item.get("src") if method == "http" else None),
        include=list(item.get("include") or []),
        exclude=list(item.get("exclude") or []),
        git_url=git_clone_url(item["src"]) if method == "git" else None,
        packages=list(item.get("packages") or []),
        docker_image=item.get("docker_image"),
        http_engine=engine,
        revision=(item.get("pinned_revision") or None),
        connections=int(settings.get("aria2_connections") or 4),
        wheel_python=str(settings.get("wheel_python") or "3.12"),
        wheel_platform=str(settings.get("wheel_platform") or "win_amd64"),
        repo_type=repo_type_of(item),
        source=str(item.get("source") or ""),
    )


def safe_arg(value: str | None, what: str) -> str:
    """Refuse values that a command-line tool would read as an option."""
    text = value or ""
    if not text or text.startswith("-") or any(ch in text for ch in "\r\n\0"):
        raise ValueError(f"Refusing an unsafe {what}: {text[:60]!r}")
    return text


def hf_argv(spec: DownloadSpec) -> list[str]:
    argv = ["hf", "download", safe_arg(spec.repo_id, "repo id")]
    if spec.repo_type in {"dataset", "space"}:
        argv.extend(["--repo-type", spec.repo_type])
    for pattern in spec.include:
        argv.extend(["--include", pattern])
    for pattern in spec.exclude:
        argv.extend(["--exclude", pattern])
    if spec.revision:
        argv.extend(["--revision", safe_arg(spec.revision, "revision")])
    argv.extend(["--local-dir", spec.dest])
    return argv


def git_argv(spec: DownloadSpec) -> list[str]:
    git_dir = Path(spec.dest) / ".git"
    if git_dir.exists():
        return ["git", "-C", spec.dest, "pull", "--ff-only"]
    return ["git", "clone", "--", safe_arg(spec.git_url, "git URL"), spec.dest]


def partial_path(dest: str) -> str:
    """Where a direct download writes until it finishes. The final name only ever holds a whole file."""
    return str(dest) + ".partial"


def publish_partial(dest: str) -> bool:
    """Move a finished .partial onto the final name. True when something was moved."""
    from app.paths import long_path

    partial = Path(long_path(partial_path(dest)))
    if not partial.is_file():
        return False
    _fsync_path(partial)
    os.replace(partial, long_path(str(dest)))
    return True


def _fsync_path(path: Path) -> None:
    with open(path, "rb+") as handle:
        os.fsync(handle.fileno())


SMB_WRITE_TRIES = 3


def _retry_io(action, what: str):
    """Run one read or write, retrying a transient share error a few times before giving up."""
    last: OSError | None = None
    for attempt in range(SMB_WRITE_TRIES):
        try:
            return action()
        except OSError as exc:
            if not is_transient_error(str(exc)) and getattr(exc, "errno", None) not in TRANSIENT_ERRNOS:
                raise
            last = exc
            time.sleep(0.2 * (attempt + 1))
    raise OSError(f"{what} failed {SMB_WRITE_TRIES} times on the archive share: {last}")


TRANSIENT_ERRNOS = {5, 11, 64, 110, 112, 121}  # EIO, EAGAIN, and Windows network-name and timeout codes


def curl_argv(spec: DownloadSpec, limit_bps: float) -> list[str]:
    binary = "curl.exe" if os.name == "nt" else "curl"
    argv = [binary, "-L", "--fail", "--retry", "3", "-C", "-", "--create-dirs", "-o", partial_path(spec.dest)]
    if limit_bps and limit_bps > 0:
        kilobytes = max(1, int(limit_bps / 1024))
        argv.extend(["--limit-rate", f"{kilobytes}K"])
    argv.extend(["--", safe_arg(spec.url, "download URL")])
    return argv


def aria2_binary() -> str | None:
    return shutil.which("aria2c") or shutil.which("aria2c.exe")


def aria2_argv(spec: DownloadSpec, limit_bps: float, connections: int = 4, binary: str = "aria2c") -> list[str]:
    """aria2c with resume, a few connections per file and no renamed copies."""
    dest = Path(spec.dest)
    count = max(1, min(16, int(connections or 1)))
    argv = [
        binary,
        "--continue=true",
        f"--max-connection-per-server={count}",
        f"--split={count}",
        "--min-split-size=20M",
        "--file-allocation=none",
        "--auto-file-renaming=false",
        "--allow-overwrite=false",
        "--max-tries=5",
        "--retry-wait=5",
        "--summary-interval=0",
        "--console-log-level=warn",
        "--download-result=hide",
        f"--dir={dest.parent}",
        f"--out={dest.name}.partial",
    ]
    if limit_bps and limit_bps > 0:
        argv.append(f"--max-overall-download-limit={max(1, int(limit_bps / 1024))}K")
    # safe_arg refuses a URL that aria2c would read as an option.
    argv.append(safe_arg(spec.url, "download URL"))
    return argv


def pip_argv(spec: DownloadSpec) -> list[str]:
    from app.util import pip_command
    from app.wheels import pip_target_args

    packages = [safe_arg(name, "package name") for name in spec.packages]
    return pip_command("download", *pip_target_args(spec.wheel_python, spec.wheel_platform), *packages, "-d", spec.dest)


class SubprocessRunner:
    def start(self, argv: list[str], env: dict, cwd: str | None = None) -> ProcHandle:
        process = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        return ProcHandle(process)


class ProcHandle:
    def __init__(self, process: subprocess.Popen):
        self.process = process
        self.logs: list[str] = []
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self) -> None:
        if not self.process.stdout:
            return
        for line in self.process.stdout:
            self.logs.append(line.rstrip("\n"))
            if len(self.logs) > 400:
                self.logs = self.logs[-400:]

    def running(self) -> bool:
        return self.process.poll() is None

    def returncode(self) -> int | None:
        return self.process.poll()

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()


class RecordingRunner:
    """Test double. Optionally finishes immediately with scripted logs."""

    def __init__(self, code: int = 0, logs: list[str] | None = None):
        self.code = code
        self.logs = list(logs or ["done"])
        self.calls: list[dict] = []

    def start(self, argv: list[str], env: dict, cwd: str | None = None):
        self.calls.append({"argv": list(argv), "env": dict(env), "cwd": cwd})
        return ImmediateProc(self.code, list(self.logs))


class ImmediateProc:
    def __init__(self, code: int, logs: list[str]):
        self._code = code
        self.logs = logs

    def running(self) -> bool:
        return False

    def returncode(self) -> int:
        return self._code

    def stop(self) -> None:
        return None


class RealDownloader:
    def __init__(self, runner=None):
        self.runner = runner or SubprocessRunner()
        self._capped: list = []  # curl and aria2 children that got a share of the speed cap

    def capped_share(self, limiter: RateLimiter) -> float:
        """The cap split across the curl and aria2 downloads running now plus the one starting."""
        if not limiter.enabled or limiter.bytes_per_sec <= 0:
            return 0.0
        self._capped = [proc for proc in self._capped if proc.running()]
        return limiter.bytes_per_sec / (len(self._capped) + 1)

    def start(self, spec: DownloadSpec, limiter: RateLimiter, token: str | None) -> Handle:
        if spec.method == "http" and spec.source == "civitai" and token:
            # A token on a curl or aria2 command line would show in the process list.
            return PythonHttpHandle(spec, limiter, token, auth=token)
        if spec.method == "http" and spec.http_engine == "aria2" and not aria2_binary():
            handle = PythonHttpHandle(spec, limiter, token)
            handle.progress.logs.append("aria2c is not installed, so this download uses the built-in Python engine.")
            return handle
        if spec.method == "http" and spec.http_engine == "python":
            return PythonHttpHandle(spec, limiter, token)
        if spec.method == "docker":
            env = os.environ.copy()
            return DockerHandle(spec, self.runner, env)
        if spec.method in {"modelscope", "ollama"}:
            # The Hugging Face token stays home: these sources get no token at all.
            from app.sources import modelscope, ollama
            from app.sources.multifile import MultiFileHandle

            source = modelscope if spec.method == "modelscope" else ollama
            return MultiFileHandle(spec, limiter, source.resolver(), label="files" if spec.method == "modelscope" else "blobs")
        if spec.method == "git":
            env = os.environ.copy()
            # Fetch LFS objects in one pull after the clone, not one by one during checkout,
            # so a dropped connection cannot leave a half-written object that looks finished.
            env["GIT_LFS_SKIP_SMUDGE"] = "1"
            parent = str(Path(spec.dest).parent)
            try:
                Path(parent).mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
            return GitCheckoutHandle(spec, self.runner, env)
        if spec.method in {"hf_snapshot", "hf_files"}:
            from app.hf_download import HfHubHandle, huggingface_hub_ready

            if huggingface_hub_ready() and isinstance(self.runner, SubprocessRunner):
                parent = str(Path(spec.dest).parent)
                try:
                    Path(parent).mkdir(parents=True, exist_ok=True)
                except OSError:
                    pass
                return HfHubHandle(spec, token)
        argv = self._argv(spec, limiter)
        env = os.environ.copy()
        if token:
            env["HF_TOKEN"] = token
            env["HUGGING_FACE_HUB_TOKEN"] = token
        parent = str(Path(spec.dest).parent)
        try:
            Path(parent).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        proc = self.runner.start(argv, env, cwd=None)
        if spec.method == "http" and limiter.enabled and limiter.bytes_per_sec > 0:
            self._capped.append(proc)
        return ProcDownloadHandle(spec, proc, token)

    def _argv(self, spec: DownloadSpec, limiter: RateLimiter) -> list[str]:
        if spec.method in {"hf_snapshot", "hf_files"}:
            return hf_argv(spec)
        if spec.method == "git":
            return git_argv(spec)
        if spec.method == "http":
            share = self.capped_share(limiter)
            if spec.http_engine == "aria2":
                return aria2_argv(spec, share, spec.connections, aria2_binary() or "aria2c")
            return curl_argv(spec, share)
        if spec.method == "pip":
            Path(spec.dest).mkdir(parents=True, exist_ok=True)
            return pip_argv(spec)
        raise ValueError(f"cannot download method {spec.method}")


class Handle:
    def poll(self) -> Progress:
        raise NotImplementedError

    def pause(self) -> None:
        raise NotImplementedError

    def cancel(self) -> None:
        raise NotImplementedError


class ProcDownloadHandle(Handle):
    def __init__(self, spec: DownloadSpec, proc, token: str | None):
        self.spec = spec
        self.proc = proc
        self.token = token
        self.control = Control()
        self._saw_stop = False
        self._measured_at = 0.0
        self._measured = 0

    MEASURE_SECONDS = 2.0

    def _bytes(self, fresh: bool = False) -> int:
        """Folder sizes on a NAS are slow to add up, so measure at most every two seconds."""
        now = time.monotonic()
        if fresh or not self._measured_at or now - self._measured_at >= self.MEASURE_SECONDS:
            self._measured = _measure_bytes(self.spec.dest)
            self._measured_at = now
        return self._measured

    def pause(self) -> None:
        self.control.pause.set()
        self.proc.stop()

    def cancel(self) -> None:
        self.control.cancel.set()
        self.proc.stop()

    def poll(self) -> Progress:
        logs = [redact(line, self.token) for line in list(getattr(self.proc, "logs", []))]
        running = self.proc.running() and not self.control.cancel.is_set() and not self.control.pause.is_set()
        done = self._bytes(fresh=not running)
        if self.control.cancel.is_set():
            return Progress(bytes_done=done, bytes_total=self.spec.bytes_total or None, cancelled=True, logs=logs)
        if self.control.pause.is_set():
            return Progress(bytes_done=done, bytes_total=self.spec.bytes_total or None, paused=True, logs=logs)
        if self.proc.running():
            return Progress(bytes_done=done, bytes_total=self.spec.bytes_total or None, logs=logs)
        code = self.proc.returncode()
        if code == 0:
            if self.spec.method == "http":
                try:
                    publish_partial(self.spec.dest)
                except OSError as exc:
                    error = f"The download finished but could not be moved into place, so it stays as .partial: {exc}"
                    return Progress(failed=True, transient=True, error=error, logs=logs + [error])
            _touch_dest_if_needed(self.spec)
            record: dict = {}
            if self.spec.method == "pip":
                try:
                    from app.wheels import write_lock

                    lock = write_lock(self.spec.dest, self.spec.wheel_python, self.spec.wheel_platform)
                except OSError as exc:
                    error = f"The wheels downloaded but the lock file could not be written: {exc}"
                    return Progress(failed=True, transient=True, error=error, logs=logs + [error])
                record = {"wheel_lock_count": len(lock["wheels"]), "wheel_target": f"{lock['python']} {lock['platform']}"}
                logs = logs + [f"Locked {len(lock['wheels'])} wheels for Python {lock['python']} on {lock['platform']}"]
            total = self.spec.bytes_total or done or 1
            return Progress(finished=True, bytes_done=max(done, 1), bytes_total=total, logs=logs + ["finished"], record=record)
        error = "\n".join(logs[-12:]) or f"process exited {code}"
        return Progress(
            failed=True,
            transient=is_transient_error(error),
            error=error,
            logs=logs,
            bytes_done=done,
            bytes_total=self.spec.bytes_total or None,
        )


class PythonHttpHandle(Handle):
    def __init__(self, spec: DownloadSpec, limiter: RateLimiter, token: str | None, auth: str | None = None):
        self.auth = auth
        self.spec = spec
        self.limiter = limiter
        self.token = token
        self.control = Control()
        self.progress = Progress(bytes_total=spec.bytes_total or None, logs=[f"GET {spec.url}"])
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def pause(self) -> None:
        self.control.pause.set()

    def cancel(self) -> None:
        self.control.cancel.set()

    def poll(self) -> Progress:
        current = self.progress
        current.logs = [redact(line, self.token) for line in current.logs]
        return current

    def _run(self) -> None:
        try:
            download_http(self.spec, self.limiter, self.control, self.progress, auth=self.auth)
        except Exception as exc:  # noqa: BLE001 - surface any socket error to the queue
            if self.control.cancel.is_set():
                self.progress.cancelled = True
            elif self.control.pause.is_set():
                self.progress.paused = True
            else:
                self.progress.failed = True
                self.progress.error = redact(str(exc), self.token)
                self.progress.transient = is_transient_error(str(exc))
            self.progress.logs.append(redact(str(exc), self.token))


def retry_after_seconds(value) -> float:
    """Seconds from a Retry-After header (a number or an HTTP date), capped at one hour."""
    if value in (None, ""):
        return 0.0
    text = str(value).strip()
    try:
        seconds = float(text)
    except ValueError:
        from email.utils import parsedate_to_datetime

        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return 0.0
        from datetime import UTC, datetime

        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - datetime.now(UTC)).total_seconds()
    return max(0.0, min(3600.0, seconds))


def download_http(spec: DownloadSpec, limiter: RateLimiter, control: Control, progress: Progress, auth: str | None = None) -> None:
    from app.paths import long_path

    dest = Path(long_path(spec.dest))
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = Path(long_path(partial_path(spec.dest)))
    done = partial.stat().st_size if partial.exists() else 0
    headers = {"User-Agent": "offline-ai-archive/1.0"}
    validator = _read_validator(partial) if done else None
    if done:
        headers["Range"] = f"bytes={done}-"
        if validator:
            # The server sends the rest only if the file is still the one the partial came from,
            # and the whole new file otherwise, so new bytes are never stitched onto old ones.
            headers["If-Range"] = validator
    request = Request(spec.url or "", headers=headers)  # noqa: S310 - http(s) only, checked when the item is saved
    if auth and (spec.url or "").startswith("https://civitai.com/"):
        # Unredirected: urllib does not copy it to the CDN host that Civitai redirects to.
        request.add_unredirected_header("Authorization", f"Bearer {auth}")
    try:
        response = urlopen(request, timeout=60)  # noqa: S310  # nosec B310 - user supplied http(s) only
    except HTTPError as exc:
        if exc.code == 416 and done:
            whole = _total_from_content_range((exc.headers or {}).get("Content-Range") if exc.headers is not None else None)
            if whole is not None and whole == done:
                # The partial already holds every byte: a restart after the last write, before the rename.
                _finish_partial(partial, dest, progress, done)
                return
            if whole is not None and whole < done:
                partial.unlink(missing_ok=True)
                _drop_validator(partial)
                progress.failed = True
                progress.transient = True
                progress.error = (
                    f"The partial file was larger than the file on the server ({done} of {whole} bytes), "
                    "so it was removed and the download starts again."
                )
                progress.logs.append(progress.error)
                return
        progress.failed = True
        progress.error = f"HTTP {exc.code}"
        progress.transient = exc.code in {408, 429, 500, 502, 503, 504}
        if exc.code in {429, 503}:
            wait = retry_after_seconds((exc.headers or {}).get("Retry-After") if exc.headers is not None else None)
            if wait:
                progress.retry_after = wait
                progress.error += f", the server asked to wait {int(wait)} seconds"
        progress.logs.append(progress.error)
        return
    except URLError as exc:
        progress.failed = True
        progress.error = f"connection error: {exc.reason}"
        progress.transient = True
        progress.logs.append(progress.error)
        return
    status = getattr(response, "status", 200)
    if done and status == 200:
        done = 0
    mode = "ab" if done and status == 206 else "wb"
    if mode == "wb":
        done = 0
        _write_validator(partial, response)
    total = _total_from_headers(response, done)
    progress.bytes_total = total or spec.bytes_total or None
    progress.logs.append(f"HTTP {status}, resuming at {done} bytes" if done else f"HTTP {status}")
    with partial.open(mode) as handle:
        while True:
            if control.cancel.is_set():
                progress.cancelled = True
                progress.bytes_done = done
                progress.logs.append("cancelled")
                return
            if control.pause.is_set():
                progress.paused = True
                progress.bytes_done = done
                progress.logs.append("paused")
                return
            allowed = limiter.allow(64 * 1024)
            if allowed <= 0:
                import time

                time.sleep(0.05)
                continue
            try:
                chunk = response.read(allowed)
            except OSError as exc:
                progress.failed = True
                progress.transient = True
                progress.error = f"connection error while reading: {exc}"
                progress.bytes_done = done
                progress.logs.append(progress.error)
                return
            if not chunk:
                break
            try:
                _retry_io(lambda data=chunk: handle.write(data), "Writing the download")
            except OSError as exc:
                progress.failed = True
                progress.transient = True
                progress.error = str(exc)
                progress.bytes_done = done
                progress.logs.append(progress.error)
                return
            done += len(chunk)
            progress.bytes_done = done
        try:
            handle.flush()
            os.fsync(handle.fileno())
        except OSError as exc:
            progress.failed = True
            progress.transient = True
            progress.error = f"The archive share did not confirm the write, so the file stays as .partial: {exc}"
            progress.logs.append(progress.error)
            return
    if total is not None and done != total:
        # http.client returns empty bytes when the connection closes early, not an error, so the
        # count is the only proof the file is whole. The partial stays and the next try resumes.
        progress.failed = True
        progress.transient = done < total
        progress.bytes_done = done
        if done < total:
            progress.error = f"The connection ended early at {done} of {total} bytes. The download will resume."
        else:
            partial.unlink(missing_ok=True)
            _drop_validator(partial)
            progress.error = f"The server sent {done} bytes but promised {total}, so the file was removed."
        progress.logs.append(progress.error)
        return
    _finish_partial(partial, dest, progress, done)


def _finish_partial(partial: Path, dest: Path, progress: Progress, done: int) -> None:
    os.replace(partial, dest)
    _drop_validator(partial)
    progress.bytes_done = dest.stat().st_size
    progress.finished = True
    progress.logs.append("finished")


def _total_from_content_range(value) -> int | None:
    if value and "/" in str(value):
        total = str(value).rsplit("/", 1)[-1].strip()
        if total.isdigit():
            return int(total)
    return None


def _validator_path(partial: Path) -> Path:
    return Path(str(partial) + ".validator")


def _read_validator(partial: Path) -> str | None:
    """The ETag (or Last-Modified date) of the response a partial file started from."""
    try:
        text = _validator_path(partial).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    # A weak ETag cannot be used with If-Range, and a header value must stay on one line.
    if not text or text.startswith("W/") or "\n" in text or "\r" in text or len(text) > 512:
        return None
    return text


def _write_validator(partial: Path, response) -> None:
    value = response.headers.get("ETag") or response.headers.get("Last-Modified") or ""
    path = _validator_path(partial)
    try:
        if value and not value.startswith("W/") and "\n" not in value and "\r" not in value and len(value) <= 512:
            path.write_text(value, encoding="utf-8")
        else:
            path.unlink(missing_ok=True)
    except OSError:
        pass


def _drop_validator(partial: Path) -> None:
    try:
        _validator_path(partial).unlink(missing_ok=True)
    except OSError:
        pass


def _total_from_headers(response, done: int) -> int | None:
    total = _total_from_content_range(response.headers.get("Content-Range"))
    if total is not None:
        return total
    length = response.headers.get("Content-Length")
    if length and str(length).isdigit():
        return done + int(length)
    return None


def _measure_bytes(dest: str) -> int:
    path = Path(dest)
    partial = Path(str(dest) + ".partial")
    total = 0
    if path.is_file():
        total += path.stat().st_size
    elif path.is_dir():
        for child in path.rglob("*"):
            if child.is_file() and child.name not in {".download-complete.json", "SHA256SUMS"}:
                try:
                    total += child.stat().st_size
                except OSError:
                    continue
    if partial.is_file():
        total += partial.stat().st_size
    return total


def _touch_dest_if_needed(spec: DownloadSpec) -> None:
    path = Path(spec.dest)
    if spec.is_file:
        return
    path.mkdir(parents=True, exist_ok=True)


class FakeDownloader:
    """In-memory downloader for tests and the UI regression server."""

    def __init__(self, scripts: dict[str, list[str]] | None = None, polls: int = 4):
        self.scripts = {key: list(value) for key, value in (scripts or {}).items()}
        self.polls = polls

    def start(self, spec: DownloadSpec, limiter: RateLimiter, token: str | None) -> FakeHandle:
        script = self.scripts.get(spec.item_id, ["ok"])
        return FakeHandle(spec, script, self.polls, limiter, token)


class FakeHandle(Handle):
    def __init__(self, spec: DownloadSpec, script: list[str], polls: int, limiter: RateLimiter, token: str | None):
        self.spec = spec
        self.script = script
        self.polls_left = max(1, polls)
        self.limiter = limiter
        self.token = token
        self.done = 0
        self.total = spec.bytes_total or 1000
        self.paused = False
        self.cancelled = False
        self.logs = [f"starting {spec.method} {spec.label}"]
        if token:
            self.logs.append(f"token {token}")

    def pause(self) -> None:
        self.paused = True
        self.logs.append("paused")

    def cancel(self) -> None:
        self.cancelled = True
        self.logs.append("cancelled")

    def poll(self) -> Progress:
        logs = [redact(line, self.token) for line in self.logs]
        if self.cancelled:
            return Progress(bytes_done=self.done, bytes_total=self.total, cancelled=True, logs=logs)
        if self.paused:
            return Progress(bytes_done=self.done, bytes_total=self.total, paused=True, logs=logs)
        allowed = self.limiter.allow(max(1, self.total // self.polls_left))
        if allowed <= 0:
            return Progress(bytes_done=self.done, bytes_total=self.total, logs=logs + ["throttled"])
        self.done = min(self.total, self.done + allowed)
        self.polls_left -= 1
        if self.polls_left > 0 and self.done < self.total:
            return Progress(bytes_done=self.done, bytes_total=self.total, logs=logs)
        action = self.script.pop(0) if self.script else "ok"
        if action == "transient":
            self.done = min(self.done, self.total // 2)
            return Progress(
                bytes_done=self.done,
                bytes_total=self.total,
                failed=True,
                transient=True,
                error="connection reset by peer",
                logs=logs + ["connection reset by peer"],
            )
        if action == "permanent":
            return Progress(
                bytes_done=self.done,
                bytes_total=self.total,
                failed=True,
                transient=False,
                error="401 gated",
                logs=logs + ["401 gated"],
            )
        self.done = self.total
        self._write_stub()
        return Progress(finished=True, bytes_done=self.total, bytes_total=self.total, logs=logs + ["finished"])

    def _write_stub(self) -> None:
        path = Path(self.spec.dest)
        if self.spec.is_file:
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.write_bytes(b"offline-ai-archive\n")
        else:
            path.mkdir(parents=True, exist_ok=True)
            marker = path / "README.txt"
            if not marker.exists():
                marker.write_text("offline ai archive placeholder\n", encoding="utf-8")


def docker_pull_ref(spec: DownloadSpec) -> str:
    image = spec.docker_image or ""
    revision = (spec.revision or "").strip()
    if not revision:
        return image
    if revision.startswith("sha256:"):
        base = image.split("@")[0]
        leaf = base.split("/")[-1]
        if ":" in leaf:
            base = base.rsplit(":", 1)[0]
        return f"{base}@{revision}" if base else revision
    return revision


LFS_POINTER_PREFIX = b"version https://git-lfs.github.com/spec/v1"
LFS_POINTER_MAX_BYTES = 1024


def _git_base(dest: str) -> list[str]:
    """git -C <dest>, with long paths turned on for this repo on Windows."""
    if os.name == "nt":
        return ["git", "-c", "core.longpaths=true", "-C", dest]
    return ["git", "-C", dest]


def git_clone_argv(spec: DownloadSpec) -> list[str]:
    argv = ["git", "clone"]
    if os.name == "nt":
        argv += ["-c", "core.longpaths=true"]  # saved into the new clone's own config only
    return argv + ["--", safe_arg(spec.git_url, "git URL"), spec.dest]


def uses_lfs(root: str | Path) -> bool:
    """True when any .gitattributes in the work tree routes files through Git LFS."""
    base = Path(root)
    if not base.is_dir():
        return False
    for folder, dirs, files in os.walk(base):
        dirs[:] = [name for name in dirs if name != ".git"]
        if ".gitattributes" in files:
            try:
                text = (Path(folder) / ".gitattributes").read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "filter=lfs" in text:
                return True
    return False


def lfs_pointer_files(root: str | Path, limit: int = 50) -> list[str]:
    """Work-tree files that are still Git LFS pointers instead of the real bytes."""
    base = Path(root)
    found: list[str] = []
    if not base.is_dir():
        return found
    for folder, dirs, files in os.walk(base):
        dirs[:] = [name for name in dirs if name != ".git"]
        for name in files:
            path = Path(folder) / name
            try:
                if path.is_symlink() or path.stat().st_size > LFS_POINTER_MAX_BYTES:
                    continue
                with path.open("rb") as handle:
                    head = handle.read(len(LFS_POINTER_PREFIX))
            except OSError:
                continue
            if head == LFS_POINTER_PREFIX:
                found.append(path.relative_to(base).as_posix())
                if len(found) >= limit:
                    return found
    return found


def lfs_binary() -> str | None:
    return shutil.which("git-lfs")


class GitCheckoutHandle(Handle):
    """Clone or update a git repo, check out a pinned commit, then pull Git LFS objects.

    The item finishes only when no LFS pointer file is left in the work tree.
    """

    def __init__(self, spec: DownloadSpec, runner, env: dict, lfs_finder=None):
        self.spec = spec
        self.runner = runner
        self.env = env
        self.control = Control()
        self.logs: list[str] = []
        self.lfs_finder = lfs_finder or lfs_binary
        git_dir = Path(spec.dest) / ".git"
        if git_dir.exists() and spec.revision:
            # An older clone may not have the pinned commit yet, so fetch before checking out.
            self.phase = "fetch"
            self.logs.append("git fetch --tags origin")
            self.proc = runner.start(_git_base(spec.dest) + ["fetch", "--tags", "origin"], env)
        elif git_dir.exists():
            self.phase = "pull"
            self.logs.append("git pull --ff-only")
            self.proc = runner.start(_git_base(spec.dest) + ["pull", "--ff-only"], env)
        else:
            self.phase = "clone"
            self.logs.append(f"git clone {spec.git_url}")
            self.proc = runner.start(git_clone_argv(spec), env)

    def _start_checkout(self) -> None:
        self.logs.append(f"git checkout {self.spec.revision}")
        self.proc = self.runner.start(_git_base(self.spec.dest) + ["checkout", "--detach", safe_arg(self.spec.revision, "revision")], self.env)

    def pause(self) -> None:
        self.control.pause.set()
        self.proc.stop()

    def cancel(self) -> None:
        self.control.cancel.set()
        self.proc.stop()

    def _after_tree(self) -> Progress | None:
        """Start the LFS pull when the repo needs one. Returns a Progress when it fails or is running."""
        if not uses_lfs(self.spec.dest):
            return None
        if not self.lfs_finder():
            error = "This repo stores files with Git LFS, and git-lfs is not installed. Install Git with LFS (Git for Windows includes it), then retry."
            self.logs.append(error)
            return Progress(failed=True, transient=False, error=error, logs=list(self.logs), record={"lfs_status": "unavailable"})
        self.phase = "lfs"
        self.logs.append("git lfs pull")
        self.proc = self.runner.start(_git_base(self.spec.dest) + ["lfs", "pull"], self.env)
        return Progress(bytes_total=self.spec.bytes_total or None, logs=list(self.logs))

    def _finish(self, logs: list[str]) -> Progress:
        pointers = lfs_pointer_files(self.spec.dest)
        if pointers:
            shown = ", ".join(pointers[:5]) + (f" and {len(pointers) - 5} more" if len(pointers) > 5 else "")
            error = f"Git LFS files are still pointers, not the real files: {shown}."
            # A pull that stopped early can leave pointers, so that case retries.
            return Progress(failed=True, transient=self.phase == "lfs", error=error, logs=logs + [error], record={"lfs_status": "pointers"})
        status = "ok" if uses_lfs(self.spec.dest) else None
        record = {"lfs_status": status} if status else {}
        return Progress(finished=True, bytes_done=self.spec.bytes_total or 1, bytes_total=self.spec.bytes_total or 1, logs=logs + ["finished"], record=record)

    def poll(self) -> Progress:
        logs = list(self.logs) + list(getattr(self.proc, "logs", []))
        if self.control.cancel.is_set():
            return Progress(cancelled=True, logs=logs, bytes_total=self.spec.bytes_total or None)
        if self.control.pause.is_set():
            return Progress(paused=True, logs=logs, bytes_total=self.spec.bytes_total or None)
        if self.proc.running():
            return Progress(bytes_total=self.spec.bytes_total or None, logs=logs)
        if self.proc.returncode() != 0:
            error = "\n".join(logs[-8:]) or "git failed"
            return Progress(failed=True, transient=is_transient_error(error), error=error, logs=logs)
        if self.phase in {"clone", "fetch"} and self.spec.revision:
            self.phase = "checkout"
            self._start_checkout()
            return Progress(bytes_total=self.spec.bytes_total or None, logs=self.logs)
        if self.phase in {"clone", "fetch", "pull", "checkout"}:
            started = self._after_tree()
            if started is not None:
                return started
        return self._finish(logs)


class DockerHandle(Handle):
    """docker pull, record the image digest, then docker save to a .partial file and rename it.

    A save that is killed part way leaves the earlier good tar at the final name untouched.
    """

    def __init__(self, spec: DownloadSpec, runner, env: dict):
        self.spec = spec
        self.runner = runner
        self.env = env
        self.control = Control()
        self.phase = "pull"
        self.ref = docker_pull_ref(spec)
        self.digest = ""
        self.partial = str(spec.dest) + ".partial"
        self.logs = [f"docker pull {self.ref}"]
        self.proc = runner.start(["docker", "pull", safe_arg(self.ref, "image reference")], env)

    def pause(self) -> None:
        self.control.pause.set()
        self.proc.stop()

    def cancel(self) -> None:
        self.control.cancel.set()
        self.proc.stop()

    def poll(self) -> Progress:
        logs = list(self.logs) + list(getattr(self.proc, "logs", []))
        if self.control.cancel.is_set():
            return Progress(cancelled=True, logs=logs, bytes_total=self.spec.bytes_total or None)
        if self.control.pause.is_set():
            return Progress(paused=True, logs=logs, bytes_total=self.spec.bytes_total or None)
        if self.proc.running():
            return Progress(bytes_total=self.spec.bytes_total or None, logs=logs)
        if self.proc.returncode() != 0 and self.phase != "inspect":
            error = "\n".join(logs[-8:]) or "docker failed"
            return Progress(failed=True, transient=is_transient_error(error), error=error, logs=logs)
        if self.phase == "pull":
            self.phase = "inspect"
            self.logs.append("docker image inspect (RepoDigests)")
            argv = ["docker", "image", "inspect", "--format", "{{index .RepoDigests 0}}", safe_arg(self.ref, "image reference")]
            self.proc = self.runner.start(argv, self.env)
            return Progress(bytes_total=self.spec.bytes_total or None, logs=list(self.logs))
        if self.phase == "inspect":
            self.digest = repo_digest(getattr(self.proc, "logs", []))
            if self.digest:
                self.logs.append(f"Image digest {self.digest}")
            self.phase = "save"
            Path(self.spec.dest).parent.mkdir(parents=True, exist_ok=True)
            try:
                Path(self.partial).unlink(missing_ok=True)
            except OSError:
                pass
            self.logs.append(f"docker save -o {self.partial}")
            self.proc = self.runner.start(["docker", "save", "-o", self.partial, self.ref], self.env)
            return Progress(bytes_total=self.spec.bytes_total or None, logs=list(self.logs))
        try:
            if Path(self.partial).exists():
                os.replace(self.partial, self.spec.dest)
            elif not Path(self.spec.dest).exists():
                raise OSError("docker save did not write the image file")
        except OSError as exc:
            error = f"Could not move the saved image into place: {exc}"
            return Progress(failed=True, transient=True, error=error, logs=logs + [error])
        record = {"resolved_revision": self.digest, "revision_source": "docker"} if self.digest else {}
        done = logs + ([f"Saved image {self.digest}"] if self.digest else []) + ["finished"]
        return Progress(finished=True, bytes_done=self.spec.bytes_total or 1, bytes_total=self.spec.bytes_total or 1, logs=done, record=record)


def repo_digest(lines) -> str:
    """The sha256 digest from docker image inspect output such as name@sha256:abc."""
    for line in lines or []:
        text = str(line).strip()
        if "@sha256:" in text:
            digest = text.split("@", 1)[1].split()[0]
            if len(digest) == 71:
                return digest
    return ""


def complete_marker_path(spec: DownloadSpec) -> Path:
    """The small file beside the download that says the transfer finished."""
    if spec.is_file:
        return Path(str(spec.dest) + ".download-complete.json")
    return Path(spec.dest) / ".download-complete.json"


def write_complete_marker(spec: DownloadSpec, byte_count: int) -> None:
    from app.util import atomic_write_json

    # Written in the same folder as the download, so the rename stays on one share.
    atomic_write_json(complete_marker_path(spec), {"item_id": spec.item_id, "bytes": byte_count})


def read_complete_marker(spec: DownloadSpec) -> dict | None:
    """The marker for this item, or None when it is absent, torn or for another item."""
    import json

    path = complete_marker_path(spec)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("item_id") != spec.item_id:
        return None
    return payload


def clear_complete_marker(spec: DownloadSpec) -> None:
    try:
        complete_marker_path(spec).unlink(missing_ok=True)
    except OSError:
        pass