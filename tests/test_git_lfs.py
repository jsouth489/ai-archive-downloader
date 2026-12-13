"""Git items finish only when no Git LFS pointer is left in the work tree."""

from pathlib import Path

from app.downloaders import (
    LFS_POINTER_PREFIX,
    DownloadSpec,
    GitCheckoutHandle,
    RealDownloader,
    RecordingRunner,
    lfs_pointer_files,
    uses_lfs,
)
from app.installers import install_plan
from app.throttle import RateLimiter
from tests.conftest import git_args

POINTER = LFS_POINTER_PREFIX + b"\noid sha256:" + b"a" * 64 + b"\nsize 1234\n"


def _spec(dest, revision=None):
    return DownloadSpec(item_id="g", method="git", dest=str(dest), is_file=False, label="g", git_url="https://github.com/a/b.git", revision=revision)


class TreeRunner(RecordingRunner):
    """Writes a work tree when the clone runs, and real bytes when git lfs pull runs."""

    def __init__(self, dest: Path, files: dict, pulled: dict | None = None):
        super().__init__()
        self.dest = dest
        self.files = files
        self.pulled = pulled or {}

    def start(self, argv, env, cwd=None):
        proc = super().start(argv, env, cwd)
        if "clone" in argv:
            (self.dest / ".git").mkdir(parents=True, exist_ok=True)
            for name, data in self.files.items():
                (self.dest / name).parent.mkdir(parents=True, exist_ok=True)
                (self.dest / name).write_bytes(data)
        if argv[-2:] == ["lfs", "pull"]:
            for name, data in self.pulled.items():
                (self.dest / name).write_bytes(data)
        return proc


def _run(handle, limit=6):
    for _ in range(limit):
        progress = handle.poll()
        if progress.finished or progress.failed:
            return progress
    return progress


def test_clone_then_lfs_pull_then_finished(tmp_path):
    dest = tmp_path / "repo"
    runner = TreeRunner(dest, {".gitattributes": b"*.bin filter=lfs diff=lfs merge=lfs -text\n", "model.bin": POINTER}, {"model.bin": b"real weights"})
    handle = GitCheckoutHandle(_spec(dest), runner, {"GIT_LFS_SKIP_SMUDGE": "1"}, lfs_finder=lambda: "/usr/bin/git-lfs")
    progress = _run(handle)
    assert progress.finished and progress.record == {"lfs_status": "ok"}
    argvs = [git_args(call["argv"]) for call in runner.calls]
    assert argvs[0][:2] == ["git", "clone"]
    assert argvs[1][-2:] == ["lfs", "pull"] and argvs[1][:3] == ["git", "-C", str(dest)]
    assert all(call["env"].get("GIT_LFS_SKIP_SMUDGE") == "1" for call in runner.calls)


def test_pinned_clone_checks_out_before_the_lfs_pull(tmp_path):
    dest = tmp_path / "repo"
    runner = TreeRunner(dest, {".gitattributes": b"*.bin filter=lfs\n", "model.bin": POINTER}, {"model.bin": b"real"})
    handle = GitCheckoutHandle(_spec(dest, "d" * 40), runner, {}, lfs_finder=lambda: "git-lfs")
    assert _run(handle).finished
    argvs = [git_args(call["argv"]) for call in runner.calls]
    steps = [argv[3] if argv[1] == "-C" else argv[1] for argv in argvs]
    assert steps == ["clone", "checkout", "lfs"]


def test_a_pointer_left_after_the_pull_fails(tmp_path):
    dest = tmp_path / "repo"
    runner = TreeRunner(dest, {".gitattributes": b"*.bin filter=lfs\n", "model.bin": POINTER})
    handle = GitCheckoutHandle(_spec(dest), runner, {}, lfs_finder=lambda: "git-lfs")
    progress = _run(handle)
    assert progress.failed and not progress.finished
    assert progress.record == {"lfs_status": "pointers"} and "model.bin" in progress.error
    assert progress.transient is True  # an interrupted pull can be retried


def test_missing_git_lfs_fails_and_names_it(tmp_path):
    dest = tmp_path / "repo"
    runner = TreeRunner(dest, {".gitattributes": b"*.bin filter=lfs\n", "model.bin": POINTER})
    handle = GitCheckoutHandle(_spec(dest), runner, {}, lfs_finder=lambda: None)
    progress = _run(handle)
    assert progress.failed and progress.record == {"lfs_status": "unavailable"}
    assert "git-lfs is not installed" in progress.error
    assert not any(call["argv"][-2:] == ["lfs", "pull"] for call in runner.calls)


def test_a_repo_without_lfs_needs_no_pull_and_no_git_lfs(tmp_path):
    dest = tmp_path / "repo"
    runner = TreeRunner(dest, {"main.c": b"int main(){}\n"})
    handle = GitCheckoutHandle(_spec(dest), runner, {}, lfs_finder=lambda: None)
    progress = _run(handle)
    assert progress.finished and progress.record == {}
    assert len(runner.calls) == 1


def test_an_existing_clone_pulls_fast_forward(tmp_path):
    dest = tmp_path / "repo"
    (dest / ".git").mkdir(parents=True)
    runner = RecordingRunner()
    handle = GitCheckoutHandle(_spec(dest), runner, {}, lfs_finder=lambda: None)
    assert _run(handle).finished
    assert git_args(runner.calls[0]["argv"])[3:] == ["pull", "--ff-only"]


def test_real_downloader_routes_every_git_item_through_the_lfs_aware_handle(tmp_path):
    runner = RecordingRunner()
    handle = RealDownloader(runner).start(_spec(tmp_path / "repo"), RateLimiter(None), None)
    assert isinstance(handle, GitCheckoutHandle)
    assert runner.calls[0]["env"]["GIT_LFS_SKIP_SMUDGE"] == "1"


def test_pointer_scan_skips_the_git_folder_and_large_files(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "obj").write_bytes(POINTER)
    (tmp_path / "big.bin").write_bytes(LFS_POINTER_PREFIX + b"x" * 5000)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "w.bin").write_bytes(POINTER)
    assert lfs_pointer_files(tmp_path) == ["sub/w.bin"]
    assert not uses_lfs(tmp_path)
    (tmp_path / "sub" / ".gitattributes").write_text("*.bin filter=lfs\n")
    assert uses_lfs(tmp_path)


def test_git_lfs_install_plan(tmp_path):
    assert install_plan("git_lfs", {"os": "Darwin", "managers": ["brew"]})["argv"] == ["brew", "install", "git-lfs"]
    assert "Git.Git" in install_plan("git_lfs", {"os": "Windows", "managers": ["winget"]})["argv"]
