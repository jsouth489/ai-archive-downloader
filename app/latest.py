"""Live release lookup for installers that publish a GitHub release or a vendor page."""

from __future__ import annotations

import json
from urllib.request import Request, urlopen

VENDOR_PAGES = {
    "LM Studio installers (Windows, Linux, macOS)": (
        "https://lmstudio.ai/download",
        "LM Studio does not publish a fixed file size. Open the download page and pick the build for this computer.",
    ),
    "NVIDIA CUDA Toolkit 13.5.0 (Windows local installer)": (
        "https://developer.nvidia.com/cuda-downloads",
        "NVIDIA does not publish one fixed installer size. Choose Windows, x86_64, exe (local) on the download page.",
    ),
    "NVIDIA GPU driver (current Windows release)": (
        "https://www.nvidia.com/Download/index.aspx",
        "The driver installer depends on the exact GPU. Use the NVIDIA download form.",
    ),
    "Python 3.14.11 and 3.15.3 installers": (
        "https://www.python.org/downloads/",
        "Python.org lists the current Windows installers. Grab the 64-bit installers named on that page.",
    ),
    "Visual Studio Build Tools 2026 offline layout": (
        "https://learn.microsoft.com/en-us/cpp/overview/acquire-msvc",
        "Download vs_BuildTools.exe from Microsoft, then create the offline layout with the command in the catalog.",
    ),
}

ASSET_RULES = {
    "git-windows-x64-exe": lambda name: name.startswith("Git-") and name.endswith("-64-bit.exe") and "arm" not in name.lower(),
    "cmake-windows-x64-msi": lambda name: name.endswith("-windows-x86_64.msi"),
    "7zip-windows-x64-exe": lambda name: name.endswith("-x64.exe") and name.startswith("7z"),
    "roo-vsix": lambda name: name == "roo-cline-3.54.0.vsix",
}


def check_latest(item: dict, fetch=None) -> dict:
    name = item.get("name") or ""
    if name in VENDOR_PAGES:
        page, message = VENDOR_PAGES[name]
        return {"ok": True, "live": False, "message": message, "page_url": page, "version": None, "size": None, "download_url": None}
    repo = item.get("latest_repo")
    kind = item.get("latest_asset")
    if not repo or kind not in ASSET_RULES:
        page = item.get("src") if str(item.get("src") or "").startswith("http") else item.get("download_url")
        return {
            "ok": True,
            "live": False,
            "message": "This item does not have a single vendor release feed. Use the catalog source link.",
            "page_url": page,
            "version": None,
            "size": None,
            "download_url": item.get("download_url"),
        }
    releases = (fetch or default_fetch)(f"https://api.github.com/repos/{repo}/releases?per_page=20")
    if not isinstance(releases, list):
        return _no_release(repo, "GitHub did not return a release list.")
    rule = ASSET_RULES[kind]
    for release in releases:
        tag = release.get("tag_name") or ""
        if release.get("prerelease") or release.get("draft") or "rc" in tag.lower():
            continue
        for asset in release.get("assets") or []:
            asset_name = asset.get("name") or ""
            if rule(asset_name):
                return {
                    "ok": True,
                    "live": True,
                    "message": f"Latest stable {tag}: {asset_name} ({asset.get('size')} bytes).",
                    "page_url": release.get("html_url"),
                    "version": tag,
                    "size": asset.get("size"),
                    "download_url": asset.get("browser_download_url"),
                    "asset_name": asset_name,
                }
    return _no_release(repo, f"No matching stable asset was found for {repo}.")


def _no_release(repo: str, message: str) -> dict:
    return {
        "ok": False,
        "live": False,
        "message": message,
        "page_url": f"https://github.com/{repo}/releases",
        "version": None,
        "size": None,
        "download_url": None,
    }


def default_fetch(url: str):
    request = Request(url, headers={"User-Agent": "offline-ai-archive/1.0", "Accept": "application/vnd.github+json"})  # noqa: S310 - fixed https URLs
    with urlopen(request, timeout=30) as response:  # noqa: S310  # nosec B310
        return json.loads(response.read().decode())
