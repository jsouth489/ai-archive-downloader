"""Docker images are saved atomically, pinned by digest, and GHCR images ask GHCR for updates."""

from pathlib import Path

from app import checksums
from app.downloaders import DockerHandle, DownloadSpec, RecordingRunner, repo_digest
from app.revisions import docker_registry_parts

DIGEST = "sha256:" + "b" * 64


def _spec(dest, image="vllm/vllm-openai:latest"):
    return DownloadSpec(item_id="d", method="docker", dest=str(dest), is_file=True, label="d", docker_image=image)


class SaveRunner(RecordingRunner):
    """Prints a digest for inspect and writes the tar for docker save."""

    def __init__(self, save_code=0, digest_line=f"vllm/vllm-openai@{DIGEST}"):
        super().__init__()
        self.save_code = save_code
        self.digest_line = digest_line

    def start(self, argv, env, cwd=None):
        proc = super().start(argv, env, cwd)
        if argv[:3] == ["docker", "image", "inspect"]:
            proc.logs = [self.digest_line]
        if argv[:2] == ["docker", "save"]:
            Path(argv[3]).write_bytes(b"new image")
            proc._code = self.save_code
        return proc


def _run(handle, limit=10):
    for _ in range(limit):
        progress = handle.poll()
        if progress.finished or progress.failed:
            return progress
    raise AssertionError("handle never stopped")


def test_save_goes_to_a_partial_file_and_replaces_the_tar(tmp_path):
    dest = tmp_path / "img.tar"
    dest.write_bytes(b"old image")
    runner = SaveRunner()
    progress = _run(DockerHandle(_spec(dest), runner, {}))
    assert progress.finished
    save = [c["argv"] for c in runner.calls if c["argv"][:2] == ["docker", "save"]][0]
    assert save[3].endswith(".partial")
    assert dest.read_bytes() == b"new image"
    assert not Path(str(dest) + ".partial").exists()


def test_a_failed_save_keeps_the_earlier_tar(tmp_path):
    dest = tmp_path / "img.tar"
    dest.write_bytes(b"old image")
    progress = _run(DockerHandle(_spec(dest), SaveRunner(save_code=1), {}))
    assert progress.failed
    assert dest.read_bytes() == b"old image"


def test_inspect_digest_is_recorded(tmp_path):
    progress = _run(DockerHandle(_spec(tmp_path / "img.tar"), SaveRunner(), {}))
    assert progress.record["resolved_revision"] == DIGEST
    assert any(DIGEST in line for line in progress.logs)


def test_missing_digest_still_saves(tmp_path):
    progress = _run(DockerHandle(_spec(tmp_path / "img.tar"), SaveRunner(digest_line="no digest"), {}))
    assert progress.finished
    assert progress.record == {}


def test_repo_digest_parses_inspect_output():
    assert repo_digest([f"ghcr.io/open-webui/open-webui@{DIGEST}"]) == DIGEST
    assert repo_digest(["nothing here"]) == ""


def test_registry_parts():
    assert docker_registry_parts("ghcr.io/open-webui/open-webui:main") == ("ghcr.io", "open-webui/open-webui", "main")
    assert docker_registry_parts("vllm/vllm-openai")[0] == "docker.io"
    assert docker_registry_parts("index.docker.io/lmsysorg/sglang:latest")[0] == "docker.io"


def test_ghcr_digest_never_asks_docker_hub(monkeypatch):
    seen = []

    class Resp:
        def __init__(self, body=b"", headers=None):
            self.body = body
            self.headers = headers or {}

        def read(self, size=-1):
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=0):
        url = req.full_url if hasattr(req, "full_url") else req
        seen.append(url)
        if "token" in url:
            return Resp(b'{"token": "t"}')
        return Resp(headers={"Docker-Content-Digest": DIGEST})

    monkeypatch.setattr(checksums, "urlopen", fake_urlopen)
    info = checksums.default_fetch("https://ghcr.io/v2/open-webui/open-webui/manifests/main")
    assert info["digest"] == DIGEST
    assert seen and all("hub.docker.com" not in u for u in seen)


def test_upstream_check_asks_the_right_registry():
    from app.revisions import _docker_upstream

    urls = []

    def fetch(url, token=None):
        urls.append(url)
        return {"digest": DIGEST}

    assert _docker_upstream({"docker_image": "ghcr.io/open-webui/open-webui:main"}, fetch)["sha"] == DIGEST
    assert urls[-1] == "https://ghcr.io/v2/open-webui/open-webui/manifests/main"
    assert _docker_upstream({"docker_image": "vllm/vllm-openai:latest"}, fetch)["sha"] == DIGEST
    assert "hub.docker.com" in urls[-1]
    assert _docker_upstream({"docker_image": "quay.io/a/b:1"}, fetch)["error"]
