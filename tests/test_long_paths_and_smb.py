"""Long Windows paths, fsync before publish, and retries for a flaky share."""

import errno
from pathlib import Path

import pytest

from app import downloaders
from app.downloaders import (
    Control,
    DownloadSpec,
    ProcDownloadHandle,
    Progress,
    RecordingRunner,
    _retry_io,
    curl_argv,
    download_http,
    publish_partial,
)
from app.paths import display_path, join_path, long_path, resolve_under
from app.throttle import RateLimiter

UNC_ROOT = "\\\\nas\\share\\AI Archive"


def test_long_unc_path_gets_the_unc_prefix_and_shows_plain():
    rel = "01-llms/" + "/".join(["deep-folder-name-" + str(n) for n in range(14)]) + "/model.safetensors"
    joined = join_path(UNC_ROOT, rel)
    assert len(joined) > 260
    assert resolve_under(UNC_ROOT, rel) == joined
    extended = long_path(joined, nt=True)
    assert extended.startswith("\\\\?\\UNC\\nas\\share\\")
    assert display_path(extended) == joined


def test_posix_and_short_paths_are_unchanged():
    long_posix = "/srv/archive/" + "x" * 300
    assert long_path(long_posix, nt=False) == long_posix
    assert long_path("C:\\short", nt=True) == "C:\\short"
    assert "\\\\?\\" not in join_path("/srv/archive", "a/" + "b" * 280)


def test_transient_write_retries_then_fails(monkeypatch):
    monkeypatch.setattr(downloaders.time, "sleep", lambda s: None)
    calls = []

    def flaky():
        calls.append(1)
        raise OSError(errno.EIO, "Input/output error on the network share")

    with pytest.raises(OSError, match="3 times"):
        _retry_io(flaky, "Writing")
    assert len(calls) == 3


def test_a_write_that_recovers_succeeds(monkeypatch):
    monkeypatch.setattr(downloaders.time, "sleep", lambda s: None)
    state = {"n": 0}

    def once():
        state["n"] += 1
        if state["n"] == 1:
            raise OSError(errno.EIO, "smb connection reset")
        return 5

    assert _retry_io(once, "Writing") == 5


def test_permanent_errors_are_not_retried(monkeypatch):
    calls = []

    def denied():
        calls.append(1)
        raise PermissionError(errno.EACCES, "Permission denied")

    with pytest.raises(PermissionError):
        _retry_io(denied, "Writing")
    assert calls == [1]


class FakeResponse:
    status = 200

    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.headers = {"Content-Length": str(sum(len(c) for c in chunks))}

    def read(self, n):
        return self.chunks.pop(0) if self.chunks else b""


def _spec(tmp_path):
    return DownloadSpec(item_id="h", method="http", dest=str(tmp_path / "f.bin"), is_file=True, label="h", url="https://github.com/a/f.bin")


def test_http_publishes_only_a_whole_file(tmp_path, monkeypatch):
    monkeypatch.setattr(downloaders, "urlopen", lambda req, timeout=0: FakeResponse([b"abc", b"def"]))
    synced = []
    real_fsync = downloaders.os.fsync
    monkeypatch.setattr(downloaders.os, "fsync", lambda fd: synced.append(fd) or real_fsync(fd))
    progress = Progress()
    download_http(_spec(tmp_path), RateLimiter(None), Control(), progress)
    assert progress.finished and (tmp_path / "f.bin").read_bytes() == b"abcdef"
    assert not (tmp_path / "f.bin.partial").exists() and synced


def test_a_mid_write_disconnect_leaves_the_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(downloaders, "urlopen", lambda req, timeout=0: FakeResponse([b"abc", b"def"]))
    monkeypatch.setattr(downloaders.time, "sleep", lambda s: None)
    real_retry = downloaders._retry_io
    count = {"n": 0}

    def failing(action, what):
        count["n"] += 1
        if count["n"] == 2:
            raise OSError("Writing the download failed 3 times on the archive share: network name no longer available")
        return real_retry(action, what)

    monkeypatch.setattr(downloaders, "_retry_io", failing)
    progress = Progress()
    download_http(_spec(tmp_path), RateLimiter(None), Control(), progress)
    assert progress.failed and progress.transient
    assert not (tmp_path / "f.bin").exists()
    assert (tmp_path / "f.bin.partial").read_bytes() == b"abc"


def test_curl_writes_a_partial_that_is_published_on_success(tmp_path):
    spec = _spec(tmp_path)
    argv = curl_argv(spec, 0)
    assert argv[argv.index("-o") + 1] == str(tmp_path / "f.bin.partial")
    Path(str(tmp_path / "f.bin.partial")).write_bytes(b"done")
    proc = RecordingRunner().start(argv, {})
    progress = ProcDownloadHandle(spec, proc, None).poll()
    assert progress.finished and (tmp_path / "f.bin").read_bytes() == b"done"


def test_publish_partial_without_a_partial_is_a_no_op(tmp_path):
    assert publish_partial(str(tmp_path / "missing.bin")) is False
