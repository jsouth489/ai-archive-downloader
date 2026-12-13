"""Checks this app's own GitHub releases for a newer version. It only reports; nothing is downloaded or replaced."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from pathlib import Path

from app import __version__
from app.util import atomic_write_json, read_json

STATE_NAME = "app_update.json"
REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
TAG = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def parse_version(text: str) -> tuple[int, int, int] | None:
    match = TAG.match(str(text or "").strip())
    return tuple(int(part) for part in match.groups()) if match else None  # type: ignore[return-value]


class SelfUpdate:
    def __init__(self, data_dir: Path, repo_getter: Callable[[], str], fetch=None, clock: Callable[[], float] = time.time):
        self.path = Path(data_dir) / STATE_NAME
        self.repo_getter = repo_getter
        self.fetch = fetch
        self.clock = clock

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
        }

    def check(self) -> dict:
        from app.latest import default_fetch

        repo = str(self.repo_getter() or "").strip()
        result = {"current": __version__, "repo": repo, "latest": "", "newer": False, "page_url": "", "checked_at": self.clock()}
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
            result["message"] = (
                f"Version {result['latest']} is out. Download it from the release page when you are ready."
                if result["newer"]
                else f"You are on the newest version ({__version__})."
            )
        atomic_write_json(self.path, result)
        return result
