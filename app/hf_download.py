"""In-process Hugging Face downloads through the bundled huggingface_hub library.

Packaged desktop builds ship huggingface_hub (and hf_xet on supported CPUs), so a
download does not need system Python or an external ``hf`` command. snapshot_download
resumes incomplete files, honors revision pins and include/exclude globs, and checks
each file against the Hub SHA-256 when the Hub publishes one.
"""

from __future__ import annotations

import threading
from pathlib import Path

from app.throttle import RateLimiter
from app.util import is_transient_error, redact


class DownloadStopped(Exception):
    """Raised from the progress bar when the queue pauses or cancels the item."""


def huggingface_hub_available() -> bool:
    try:
        import huggingface_hub  # noqa: F401
    except ImportError:
        return False
    return True


def huggingface_hub_path() -> str | None:
    try:
        import huggingface_hub
    except ImportError:
        return None
    return getattr(huggingface_hub, "__file__", None) or "huggingface_hub"


def hf_xet_available() -> bool:
    try:
        import hf_xet  # noqa: F401
    except ImportError:
        return False
    return True


def snapshot_kwargs(spec, token: str | None) -> dict:
    """Arguments for snapshot_download that match the old ``hf download`` flags."""
    from app.downloaders import safe_arg

    kwargs = {
        "repo_id": safe_arg(spec.repo_id, "repo id"),
        "local_dir": spec.dest,
        "token": token or None,
    }
    if spec.repo_type in {"dataset", "space"}:
        kwargs["repo_type"] = spec.repo_type
    if spec.include:
        kwargs["allow_patterns"] = list(spec.include)
    if spec.exclude:
        kwargs["ignore_patterns"] = list(spec.exclude)
    # Always name a revision so the download is tied to a named Hub ref. Unpinned items use main,
    # and the queue records the commit SHA it actually received.
    kwargs["revision"] = safe_arg(spec.revision, "revision") if spec.revision else "main"
    return kwargs


def local_download_cache(dest: str) -> Path:
    return Path(dest) / ".cache" / "huggingface" / "download"


def looks_resumable(dest: str) -> bool:
    cache = local_download_cache(dest)
    if not cache.is_dir():
        return False
    try:
        return any(cache.rglob("*"))
    except OSError:
        return False


class HfDownloadHandle:
    """Runs snapshot_download on a worker thread and reports folder size as progress."""

    MEASURE_SECONDS = 2.0

    def __init__(self, spec, limiter: RateLimiter, token: str | None, snapshot=None):
        from app.downloaders import Control, Progress, _measure_bytes, _touch_dest_if_needed

        self.spec = spec
        self.limiter = limiter
        self.token = token
        self.snapshot = snapshot
        self.control = Control()
        self._measure_bytes = _measure_bytes
        self._touch_dest_if_needed = _touch_dest_if_needed
        logs = [f"huggingface_hub snapshot_download {spec.repo_id}"]
        if spec.revision:
            logs.append(f"revision {spec.revision}")
        if spec.include:
            logs.append("include " + ", ".join(spec.include))
        if spec.exclude:
            logs.append("exclude " + ", ".join(spec.exclude))
        if looks_resumable(spec.dest):
            logs.append("Resuming from the files already in the download folder.")
        self.progress = Progress(bytes_total=spec.bytes_total or None, logs=logs)
        self._measured_at = 0.0
        self._measured = 0
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def pause(self) -> None:
        self.control.pause.set()

    def cancel(self) -> None:
        self.control.cancel.set()

    def poll(self):
        current = self.progress
        current.logs = [redact(line, self.token) for line in current.logs]
        if current.finished or current.failed or current.cancelled or current.paused:
            current.bytes_done = self._bytes(fresh=True)
            return current
        current.bytes_done = self._bytes()
        if current.bytes_total is None and self.spec.bytes_total:
            current.bytes_total = self.spec.bytes_total
        return current

    def _bytes(self, fresh: bool = False) -> int:
        import time

        now = time.monotonic()
        if fresh or not self._measured_at or now - self._measured_at >= self.MEASURE_SECONDS:
            self._measured = self._measure_bytes(self.spec.dest)
            self._measured_at = now
        return self._measured

    def _run(self) -> None:
        try:
            Path(self.spec.dest).mkdir(parents=True, exist_ok=True)
            download = self.snapshot or _default_snapshot
            download(**snapshot_kwargs(self.spec, self.token), tqdm_class=self._tqdm_class())
        except DownloadStopped:
            if self.control.cancel.is_set():
                self.progress.cancelled = True
                self.progress.logs.append("cancelled")
            else:
                self.progress.paused = True
                self.progress.logs.append("paused")
            return
        except Exception as exc:  # noqa: BLE001 - surface Hub and socket errors to the queue
            if self.control.cancel.is_set():
                self.progress.cancelled = True
            elif self.control.pause.is_set():
                self.progress.paused = True
            else:
                message = redact(str(exc), self.token)
                self.progress.failed = True
                self.progress.error = message
                self.progress.transient = _is_transient(exc, message)
                self.progress.logs.append(message)
            return
        self._touch_dest_if_needed(self.spec)
        done = self._bytes(fresh=True)
        total = self.spec.bytes_total or done or 1
        self.progress.bytes_done = max(done, 1)
        self.progress.bytes_total = total
        self.progress.finished = True
        self.progress.logs.append("finished")

    def _tqdm_class(self):
        control = self.control

        try:
            from tqdm.auto import tqdm as base
        except ImportError:  # pragma: no cover - tqdm ships with huggingface_hub
            base = object

        class ControlTqdm(base):  # type: ignore[misc, valid-type]
            def __init__(self, *args, **kwargs):
                kwargs["disable"] = True
                if base is object:
                    return
                super().__init__(*args, **kwargs)

            def update(self, n=1):
                if control.cancel.is_set() or control.pause.is_set():
                    raise DownloadStopped()
                if base is object:
                    return None
                return super().update(n)

        return ControlTqdm


def _default_snapshot(**kwargs):
    from huggingface_hub import snapshot_download

    revision = kwargs.pop("revision", None) or "main"
    # Unpinned items follow the named default branch. After the transfer the queue records
    # the commit SHA it received and checks every published digest, so a moved branch cannot
    # silently replace files that already passed verification.
    return snapshot_download(**kwargs, revision=revision)  # nosec B615


def _is_transient(exc: BaseException, message: str) -> bool:
    name = type(exc).__name__
    if name in {"GatedRepoError", "RepositoryNotFoundError", "RevisionNotFoundError", "LocalEntryNotFoundError"}:
        return False
    if name in {"HfHubHTTPError", "HTTPError"}:
        status = getattr(exc, "response", None)
        code = getattr(status, "status_code", None) or getattr(exc, "code", None)
        if code in {408, 429, 500, 502, 503, 504}:
            return True
        if code in {401, 403, 404}:
            return False
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return True
    return is_transient_error(message)


def whoami(token: str | None = None) -> dict:
    """Return the Hugging Face identity for this token, or the saved Hub login."""
    from huggingface_hub import HfApi

    return HfApi().whoami(token=token or None)


def saved_hub_token() -> str | None:
    try:
        from huggingface_hub import get_token
    except ImportError:
        return None
    try:
        value = get_token()
    except Exception:  # noqa: BLE001 - a missing login is not an error here
        return None
    text = (value or "").strip()
    return text or None
