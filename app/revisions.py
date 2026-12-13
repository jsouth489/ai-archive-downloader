"""Pinned upstream revisions and drift checks.

Hugging Face commit SHAs, git HEAD SHAs, and Docker image digests are recorded
on the archive state. Drift checks compare that baseline with the current
upstream id and never replace the pinned or archived value.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from app.paths import join_path
from app.util import hf_api_root

_SHA = re.compile(r"^(?:sha256:)?[A-Fa-f0-9]{7,64}$")


def is_revision(value: str | None) -> bool:
    return bool(value and _SHA.fullmatch(value.strip()))


def baseline_revision(item: dict, record: dict | None) -> str:
    record = record or {}
    pinned = (record.get("pinned_revision") or item.get("pinned_revision") or "").strip()
    if pinned:
        return pinned
    return (record.get("resolved_revision") or "").strip()


def resolve_local_revision(item: dict, base_dir: str, fetch=None, token: str | None = None) -> dict:
    """Best-effort SHA or digest for what just landed on disk. Never raises."""
    method = item.get("method") or ""
    try:
        if method in {"hf_snapshot", "hf_files"}:
            return _hf_resolved(item, fetch, token)
        if method == "git":
            return _git_head(item, base_dir)
        if method == "docker":
            return _docker_resolved(item)
    except Exception as exc:  # noqa: BLE001
        return {"sha": "", "source": "", "error": str(exc)}
    return {"sha": "", "source": ""}


def upstream_head(item: dict, fetch, token: str | None = None) -> dict:
    """Current upstream commit or digest. Never raises. Does not write state."""
    if fetch is None:
        return {"sha": "", "source": "", "error": "No revision lookup is configured."}
    method = item.get("method") or ""
    try:
        if method in {"hf_snapshot", "hf_files"}:
            return _hf_upstream(item, fetch, token)
        if method == "git":
            return _git_upstream(item, fetch)
        if method == "docker":
            return _docker_upstream(item, fetch)
    except Exception as exc:  # noqa: BLE001
        return {"sha": "", "source": "", "error": str(exc)}
    return {"sha": "", "source": "", "error": "This method has no upstream revision feed."}


def _hf_resolved(item: dict, fetch, token: str | None) -> dict:
    pinned = (item.get("pinned_revision") or "").strip()
    ref = pinned or "main"
    sha = ""
    if fetch is not None and item.get("src"):
        repo = item["src"]
        info = _call(fetch, f"https://huggingface.co/api/{hf_api_root(item)}/{repo}/revision/{ref}", token)
        sha = _sha_from(info)
        if not sha and ref == "main":
            info = _call(fetch, f"https://huggingface.co/api/{hf_api_root(item)}/{repo}", token)
            sha = _sha_from(info)
    if not sha and is_revision(pinned):
        sha = pinned
    return {"sha": sha, "source": "huggingface"}


def _hf_upstream(item: dict, fetch, token: str | None) -> dict:
    repo = item.get("src") or ""
    if "/" not in repo or repo.startswith("http"):
        return {"sha": "", "source": "huggingface", "error": "No Hugging Face repo id on this item."}
    info = _call(fetch, f"https://huggingface.co/api/{hf_api_root(item)}/{repo}", token)
    sha = _sha_from(info)
    if not sha:
        info = _call(fetch, f"https://huggingface.co/api/{hf_api_root(item)}/{repo}/revision/main", token)
        sha = _sha_from(info)
    if not sha:
        return {"sha": "", "source": "huggingface", "error": "Hugging Face did not return a commit SHA."}
    return {"sha": sha, "source": "huggingface"}


def _git_head(item: dict, base_dir: str) -> dict:
    rel = item.get("relpath") or ""
    if not rel:
        return {"sha": "", "source": "git"}
    dest = join_path(base_dir, rel)
    if not (Path(dest) / ".git").exists():
        pinned = (item.get("pinned_revision") or "").strip()
        return {"sha": pinned if is_revision(pinned) else "", "source": "git"}
    proc = subprocess.run(  # noqa: S603
        ["git", "-C", dest, "rev-parse", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
        timeout=8,
    )
    sha = (proc.stdout or "").strip()
    if proc.returncode != 0 or not sha:
        return {"sha": "", "source": "git", "error": (proc.stderr or "git rev-parse failed").strip()}
    return {"sha": sha, "source": "git"}


def _git_upstream(item: dict, fetch) -> dict:
    src = item.get("src") or ""
    if "/" not in src or src.startswith("http"):
        return {"sha": "", "source": "git", "error": "No GitHub repo id on this item."}
    info = _call(fetch, f"https://api.github.com/repos/{src}/commits/HEAD", None)
    sha = ""
    if isinstance(info, dict):
        sha = str(info.get("sha") or "")
    if not sha:
        return {"sha": "", "source": "git", "error": "GitHub did not return a commit SHA."}
    return {"sha": sha, "source": "git"}


def _docker_resolved(item: dict) -> dict:
    pinned = (item.get("pinned_revision") or "").strip()
    image = item.get("docker_image") or ""
    if "@sha256:" in image:
        digest = image.split("@", 1)[1]
        return {"sha": digest, "source": "docker"}
    if pinned.startswith("sha256:"):
        return {"sha": pinned, "source": "docker"}
    if not image:
        return {"sha": "", "source": "docker"}
    try:
        proc = subprocess.run(  # noqa: S603
            ["docker", "image", "inspect", "--format", "{{index .RepoDigests 0}}", image],
            check=False,
            capture_output=True,
            text=True,
            timeout=8,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"sha": "", "source": "docker", "error": str(exc)}
    text = (proc.stdout or "").strip()
    if "@" in text:
        return {"sha": text.split("@", 1)[1], "source": "docker"}
    return {"sha": "", "source": "docker"}


def _docker_upstream(item: dict, fetch) -> dict:
    image = (item.get("docker_image") or "").split("@")[0]
    if not image:
        return {"sha": "", "source": "docker", "error": "No Docker image on this item."}
    host, name, tag = docker_registry_parts(image)
    if host == "ghcr.io":
        info = _call(fetch, f"https://ghcr.io/v2/{name}/manifests/{tag}", None)
        digest = str(info.get("digest") or "") if isinstance(info, dict) else ""
        if not digest:
            return {"sha": "", "source": "docker", "error": "GitHub Container Registry did not return an image digest."}
        return {"sha": digest, "source": "docker"}
    if host != "docker.io":
        return {"sha": "", "source": "docker", "error": f"Drift checks do not cover the {host} registry yet."}
    info = _call(fetch, f"https://hub.docker.com/v2/repositories/{name}/tags/{tag}", None)
    digest = ""
    if isinstance(info, dict):
        digest = str(info.get("digest") or "")
        if not digest:
            images = info.get("images") or []
            if images and isinstance(images[0], dict):
                digest = str(images[0].get("digest") or "")
    if not digest:
        return {"sha": "", "source": "docker", "error": "Docker Hub did not return an image digest."}
    return {"sha": digest, "source": "docker"}


def docker_registry_parts(image: str) -> tuple[str, str, str]:
    """Split an image reference into registry host, repository name and tag."""
    body = image.split("@")[0]
    host = "docker.io"
    first = body.split("/", 1)[0]
    if "/" in body and ("." in first or ":" in first or first == "localhost"):
        host, body = first.lower(), body.split("/", 1)[1]
        if host in {"index.docker.io", "registry-1.docker.io"}:
            host = "docker.io"
    tag = "latest"
    last = body.split("/")[-1]
    if ":" in last:
        body, tag = body.rsplit(":", 1)
    if host == "docker.io" and "/" not in body:
        body = "library/" + body
    return host, body, tag or "latest"


def _docker_name_tag(image: str) -> tuple[str, str]:
    _host, name, tag = docker_registry_parts(image)
    return name, tag


def _call(fetch, url: str, token: str | None):
    try:
        return fetch(url, token)
    except TypeError:
        return fetch(url)


def _sha_from(info) -> str:
    if not isinstance(info, dict):
        return ""
    for key in ("sha", "oid"):
        value = info.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    commit = info.get("commit")
    if isinstance(commit, dict):
        oid = commit.get("oid") or commit.get("sha") or ""
        if isinstance(oid, str):
            return oid.strip()
    return ""
