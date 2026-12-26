"""Checks this app's GitHub releases, then downloads a newer artifact and verifies SHA-256.

The check still reports first. Download saves the file under the data folder, never into
the archive, and only after the digest in SHA256SUMS.txt matches. The running app is not
replaced: the verified file is handed off for the user to install.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path
from urllib.request import Request, urlopen

from app import __version__
from app.util import atomic_write_json, read_json

STATE_NAME = "app_update.json"
REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
TAG = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
SUMS_NAME = "SHA256SUMS.txt"
CHUNK = 1024 * 1024
MAX_BYTES = 2 * 1024**3


def parse_version(text: str) -> tuple[int, int, int] | None:
    match = TAG.match(str(text or "").strip())
    return tuple(int(part) for part in match.groups()) if match else None  # type: ignore[return-value]


def parse_sums(text: str) -> dict[str, str]:
    found = {}
    for line in (text or "").splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            found[parts[-1].lstrip("*")] = parts[0].lower()
    return found


def pick_asset(assets: list[dict], platform: str | None = None) -> dict | None:
    platform = platform or sys.platform
    names = [(asset, str(asset.get("name") or "")) for asset in assets if isinstance(asset, dict)]
    rules = []
    if platform == "win32":
        rules = [
            lambda name: name.startswith("OfflineAIArchive-Setup-") and name.endswith(".exe"),
            lambda name: name.startswith("OfflineAIArchive-portable-") and name.endswith(".zip"),
        ]
    elif platform == "darwin":
        rules = [
            lambda name: name.startswith("OfflineAIArchive-macos-") and name.endswith(".zip"),
            lambda name: name.endswith(".whl") and "offline_ai_archive" in name,
        ]
    else:
        rules = [lambda name: name.endswith(".whl") and "offline_ai_archive" in name]
    rules.append(lambda name: name.endswith(".whl"))
    for rule in rules:
        for asset, name in names:
            if rule(name):
                return asset
    return None


def default_download(url: str, dest: Path, cancel=None) -> tuple[str, int]:
    request = Request(url, headers={"User-Agent": "offline-ai-archive/1.0", "Accept": "application/octet-stream"})  # noqa: S310
    digest = hashlib.sha256()
    size = 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".partial")
    try:
        with urlopen(request, timeout=60) as response, partial.open("wb") as out:  # noqa: S310  # nosec B310
            while True:
                if cancel is not None and cancel.is_set():
                    raise InterruptedError
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ValueError("The release file is larger than 2 GB.")
                digest.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.replace(partial, dest)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return digest.hexdigest(), size


class SelfUpdate:
    def __init__(self, data_dir: Path, repo_getter: Callable[[], str], fetch=None, clock: Callable[[], float] = time.time, download=None):
        self.path = Path(data_dir) / STATE_NAME
        self.data_dir = Path(data_dir)
        self.repo_getter = repo_getter
        self.fetch = fetch
        self.clock = clock
        self.download_bytes = download or default_download

    def _stored(self) -> dict:
        try:
            data = read_json(self.path) or {}
        except (OSError, ValueError):
            data = {}
        return data if isinstance(data, dict) else {}

    def status(self) -> dict:
        stored = self._stored()
        return {
            "current": __version__,
            "repo": str(self.repo_getter() or ""),
            "latest": stored.get("latest") or "",
            "newer": bool(stored.get("newer")),
            "page_url": stored.get("page_url") or "",
            "checked_at": stored.get("checked_at"),
            "message": stored.get("message") or "",
            "download_path": stored.get("download_path") or "",
            "download_sha256": stored.get("download_sha256") or "",
            "verified": bool(stored.get("verified")),
        }

    def check(self) -> dict:
        from app.latest import default_fetch

        repo = str(self.repo_getter() or "").strip()
        result = {
            "current": __version__,
            "repo": repo,
            "latest": "",
            "newer": False,
            "page_url": "",
            "checked_at": self.clock(),
            "download_path": "",
            "download_sha256": "",
            "verified": False,
        }
        if not REPO_PATTERN.match(repo):
            result["message"] = "Set the app's GitHub repo (owner/name) in Settings to check for app updates."
            return result
        try:
            releases = (self.fetch or default_fetch)(f"https://api.github.com/repos/{repo}/releases?per_page=20")
        except Exception as exc:  # noqa: BLE001 - any network failure is reported, never raised
            result["message"] = f"Could not reach GitHub: {exc}. A private repo can only be checked while you are signed in on GitHub's site."
            return result
        best = None
        for release in releases if isinstance(releases, list) else []:
            if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
                continue
            version = parse_version(release.get("tag_name") or "")
            if version and (best is None or version > best[0]):
                best = (version, release)
        if best is None:
            result["message"] = "No published release was found."
        else:
            release = best[1]
            current = parse_version(__version__) or (0, 0, 0)
            result["latest"] = str(release.get("tag_name") or "")
            result["newer"] = best[0] > current
            url = str(release.get("html_url") or "")
            result["page_url"] = url if url.startswith(f"https://github.com/{repo}/") else f"https://github.com/{repo}/releases"
            result["assets"] = [
                {"name": asset.get("name"), "url": asset.get("browser_download_url"), "size": asset.get("size")}
                for asset in (release.get("assets") or [])
                if isinstance(asset, dict)
            ]
            result["message"] = (
                f"Version {result['latest']} is out. Download and verify it here, then install the saved file."
                if result["newer"]
                else f"You are on the newest version ({__version__})."
            )
        atomic_write_json(self.path, result)
        return result

    def download(self) -> dict:
        stored = self.check()
        if not stored.get("newer"):
            stored["message"] = stored.get("message") or "There is no newer release to download."
            return {**self.status(), **stored}
        assets = stored.get("assets") or []
        sums_asset = next((row for row in assets if row.get("name") == SUMS_NAME), None)
        picked = pick_asset([{"name": row.get("name"), "browser_download_url": row.get("url"), "size": row.get("size")} for row in assets])
        if picked is None:
            stored["message"] = "The release has no installer or wheel this computer can use."
            atomic_write_json(self.path, stored)
            return {**self.status(), **stored}
        if sums_asset is None or not str(sums_asset.get("url") or "").startswith("https://"):
            stored["message"] = "The release has no SHA256SUMS.txt, so the download was not started."
            atomic_write_json(self.path, stored)
            return {**self.status(), **stored}
        url = str(picked.get("browser_download_url") or "")
        if not url.startswith("https://github.com/") and not url.startswith("https://objects.githubusercontent.com/"):
            stored["message"] = "The release file is not on GitHub, so it was not downloaded."
            atomic_write_json(self.path, stored)
            return {**self.status(), **stored}
        folder = self.data_dir / "updates"
        folder.mkdir(parents=True, exist_ok=True)
        sums_path = folder / SUMS_NAME
        dest = folder / str(picked.get("name"))
        try:
            self.download_bytes(str(sums_asset["url"]), sums_path)
            expected = parse_sums(sums_path.read_text(encoding="utf-8")).get(dest.name)
            if not expected:
                raise ValueError(f"{SUMS_NAME} does not list {dest.name}.")
            digest, size = self.download_bytes(url, dest)
        except Exception as exc:  # noqa: BLE001
            stored.update(verified=False, download_path="", download_sha256="", message=f"The update download failed: {exc}")
            atomic_write_json(self.path, stored)
            return {**self.status(), **stored}
        if digest != expected:
            dest.unlink(missing_ok=True)
            stored.update(verified=False, download_path="", download_sha256="", message="The downloaded file did not match SHA256SUMS.txt, so it was deleted.")
            atomic_write_json(self.path, stored)
            return {**self.status(), **stored}
        stored.update(
            verified=True,
            download_path=str(dest),
            download_sha256=digest,
            download_bytes=size,
            message=f"Saved and verified {dest.name}. Install that file when you are ready. The running app was not replaced.",
        )
        atomic_write_json(self.path, stored)
        return {**self.status(), **stored}
