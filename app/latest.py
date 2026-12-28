"""Live version and size lookup for catalog items.

Installers with a vendor page stay on that page. Everything else asks the
upstream source: Hugging Face for repo SHA and file sizes, GitHub Releases for
the matching asset, Kiwix for the newest ZIM in a directory, and a direct HTTP
HEAD for a fixed file URL.
"""

from __future__ import annotations

import json
import re
from datetime import UTC
from email.utils import parsedate_to_datetime
from fnmatch import fnmatch
from pathlib import Path
from urllib.parse import unquote
from urllib.request import Request, urlopen

from app.util import hf_api_root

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
    "roo-vsix": lambda name: name.startswith("roo-cline-") and name.endswith(".vsix"),
}

RELEASE_DOWNLOAD = re.compile(r"^https://github\.com/([^/\s]+/[^/\s]+)/releases/download/([^/\s]+)/([^/\s?#]+)$")
RELEASE_TAG = re.compile(r"^https://github\.com/([^/\s]+/[^/\s]+)/releases/tag/([^/\s?#]+)")
KIWIX_FILE = re.compile(r"^https://download\.kiwix\.org/zim/([^/\s]+)/([^/\s?#]+\.zim)$")
KIWIX_DATE = re.compile(r"_(\d{4}-\d{2})\.zim$", re.I)
HF_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
USER_AGENT = "offline-ai-archive/1.0"
ZIM_HREF = re.compile(r'href=["\']([^"\']+\.zim)["\']', re.I)


def check_latest(item: dict, fetch=None) -> dict:
    name = item.get("name") or ""
    if name in VENDOR_PAGES:
        page, message = VENDOR_PAGES[name]
        return _result(True, False, message, page_url=page, download_url=item.get("download_url"))
    getter = fetch or default_fetch
    if _is_hf(item):
        return _check_hf(item, getter)
    repo, tag, filename = _github_target(item)
    if repo:
        return _check_github(item, getter, repo, tag, filename)
    if _kiwix_url(item):
        return _check_kiwix(item, getter)
    url = str(item.get("download_url") or "")
    if url.startswith("https://"):
        return _check_http(item, getter, url)
    page = item.get("src") if str(item.get("src") or "").startswith("http") else item.get("download_url")
    return _result(
        True,
        False,
        "This item does not have a single vendor release feed. Use the catalog source link.",
        page_url=page,
        download_url=item.get("download_url"),
    )


def asset_name_pattern(filename: str, tag: str = ""):
    """Match later release files that keep the same shape with a new version or tag."""
    text = str(filename or "")
    if tag:
        text = text.replace(tag, "\0")
        bare = tag[1:] if tag.startswith("v") else ""
        if bare:
            text = text.replace(bare, "\0")
    text = re.sub(r"\d+(?:\.\d+)+", "\0", text)
    text = re.sub(r"(?<![A-Za-z0-9])v\d+(?![A-Za-z0-9])", "\0", text)
    parts = [re.escape(part) for part in text.split("\0")]
    regex = re.compile("^" + ".+".join(parts) + "$", re.I)
    return lambda name: bool(regex.match(str(name or "")))


def default_fetch(url: str):
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json, application/json, text/html;q=0.8"})  # noqa: S310
    with urlopen(request, timeout=30) as response:  # noqa: S310  # nosec B310
        raw = response.read().decode("utf-8", errors="replace")
        headers = {key.lower(): value for key, value in response.headers.items()}
    try:
        return json.loads(raw)
    except ValueError:
        size = headers.get("content-length")
        return {
            "html": raw,
            "text": raw,
            "size": int(size) if size and str(size).isdigit() else None,
            "last_modified": headers.get("last-modified") or "",
            "url": url,
        }


def default_head(url: str) -> dict:
    request = Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})  # noqa: S310
    with urlopen(request, timeout=30) as response:  # noqa: S310  # nosec B310
        length = response.headers.get("Content-Length")
        modified = response.headers.get("Last-Modified") or ""
        final = response.geturl() or url
    size = int(length) if length and str(length).isdigit() else None
    return {"size": size, "last_modified": modified, "url": final}


def _is_hf(item: dict) -> bool:
    if item.get("kind") == "hf":
        return True
    method = str(item.get("method") or "")
    src = str(item.get("src") or "")
    return method.startswith("hf") and bool(HF_REPO.fullmatch(src))


def _github_target(item: dict) -> tuple[str, str, str]:
    url = str(item.get("download_url") or "")
    match = RELEASE_DOWNLOAD.match(url)
    repo = str(item.get("latest_repo") or "")
    tag = ""
    filename = ""
    if match:
        repo = repo or match.group(1)
        tag = match.group(2)
        filename = unquote(match.group(3))
    tag_match = RELEASE_TAG.match(str(item.get("src") or ""))
    if tag_match:
        repo = repo or tag_match.group(1)
        tag = tag or tag_match.group(2)
    if item.get("method") == "git" and item.get("kind") == "gh" and HF_REPO.fullmatch(str(item.get("src") or "")):
        repo = repo or str(item.get("src"))
    return repo, tag, filename


def _kiwix_url(item: dict) -> str:
    url = str(item.get("download_url") or "")
    return url if KIWIX_FILE.match(url) else ""


def _check_hf(item: dict, fetch) -> dict:
    repo = str(item.get("src") or "")
    root = hf_api_root(item)
    info = fetch(f"https://huggingface.co/api/{root}/{repo}?blobs=true")
    if not isinstance(info, dict):
        return _result(False, False, f"Hugging Face did not return metadata for {repo}.", page_url=f"https://huggingface.co/{repo}")
    sha = str(info.get("sha") or "")
    updated = str(info.get("lastModified") or info.get("last_modified") or "")
    files = list(info.get("siblings") or [])
    if not any(isinstance(row, dict) and row.get("size") for row in files):
        ref = sha or "main"
        tree = fetch(f"https://huggingface.co/api/{root}/{repo}/tree/{ref}?recursive=1")
        if isinstance(tree, list):
            files = tree
    size = _sum_hf_sizes(item, files)
    page = f"https://huggingface.co/{repo}"
    message = f"Latest {repo} is {sha or 'unknown'}"
    if size:
        message += f" ({size} bytes)"
    if updated:
        message += f", updated {updated}"
    message += "."
    return _result(True, True, message, page_url=page, version=sha or None, size=size or None, download_url=page, updated_at=updated or None)


def _sum_hf_sizes(item: dict, files: list) -> int:
    include = [str(part) for part in item.get("include") or [] if part]
    exclude = [str(part) for part in item.get("exclude") or [] if part]
    total = 0
    for row in files:
        if not isinstance(row, dict):
            continue
        if row.get("type") == "directory":
            continue
        path = str(row.get("rfilename") or row.get("path") or "")
        if not path:
            continue
        name = Path(path).name
        if include and not any(fnmatch(path, pattern) or fnmatch(name, pattern) for pattern in include):
            continue
        if exclude and any(fnmatch(path, pattern) or fnmatch(name, pattern) for pattern in exclude):
            continue
        total += int(row.get("size") or 0)
    return total


def _check_github(item: dict, fetch, repo: str, tag: str, filename: str) -> dict:
    releases = fetch(f"https://api.github.com/repos/{repo}/releases?per_page=20")
    if isinstance(releases, dict) and releases.get("tag_name"):
        releases = [releases]
    if not isinstance(releases, list):
        return _no_release(repo, "GitHub did not return a release list.")
    rule = _asset_rule(item, filename, tag)
    for release in releases:
        if not isinstance(release, dict):
            continue
        release_tag = str(release.get("tag_name") or "")
        if release.get("prerelease") or release.get("draft") or "rc" in release_tag.lower():
            continue
        for asset in release.get("assets") or []:
            asset_name = str(asset.get("name") or "")
            if rule(asset_name):
                size = asset.get("size")
                updated = str(release.get("published_at") or release.get("created_at") or "")
                return _result(
                    True,
                    True,
                    f"Latest stable {release_tag}: {asset_name} ({size} bytes).",
                    page_url=release.get("html_url") or f"https://github.com/{repo}/releases",
                    version=release_tag,
                    size=size,
                    download_url=asset.get("browser_download_url"),
                    updated_at=updated or None,
                    asset_name=asset_name,
                )
    return _no_release(repo, f"No matching stable asset was found for {repo}.")


def _asset_rule(item: dict, filename: str, tag: str):
    kind = item.get("latest_asset")
    if kind in ASSET_RULES:
        return ASSET_RULES[kind]
    if filename:
        return asset_name_pattern(filename, tag)
    return lambda name: bool(name) and not str(name).lower().endswith((".txt", ".sha256", ".sig", ".asc"))


def _check_kiwix(item: dict, fetch) -> dict:
    url = _kiwix_url(item)
    match = KIWIX_FILE.match(url)
    folder, filename = match.group(1), unquote(match.group(2))
    directory = f"https://download.kiwix.org/zim/{folder}/"
    listing = fetch(directory)
    html = listing if isinstance(listing, str) else (listing.get("html") or listing.get("text") or "") if isinstance(listing, dict) else ""
    names = _zim_names(html, filename)
    if not names:
        head = _head_info(fetch, url)
        return _http_result(url, head, version=_kiwix_version(filename))
    newest = names[0]
    newest_url = f"https://download.kiwix.org/zim/{folder}/{newest}"
    head = _head_info(fetch, newest_url)
    version = _kiwix_version(newest)
    size = head.get("size")
    updated = _normalize_http_date(head.get("last_modified") or "")
    message = f"Latest {newest}"
    if size:
        message += f" ({size} bytes)"
    message += "."
    return _result(True, True, message, page_url=directory, version=version, size=size, download_url=newest_url, updated_at=updated or None)


def _zim_names(html: str, current: str) -> list[str]:
    stem = KIWIX_DATE.sub("_*.zim", current)
    if stem == current:
        stem = current
    matcher = asset_name_pattern(stem.replace("*", "0"), "")
    found = []
    for href in ZIM_HREF.findall(html or ""):
        name = unquote(href.rsplit("/", 1)[-1])
        if name == current or matcher(name) or fnmatch(name, stem):
            found.append(name)
    dated = []
    for name in found:
        date = _kiwix_version(name)
        dated.append((date, name))
    dated.sort(reverse=True)
    return [name for _, name in dated]


def _kiwix_version(filename: str) -> str:
    match = KIWIX_DATE.search(filename or "")
    return match.group(1) if match else filename


def _check_http(item: dict, fetch, url: str) -> dict:
    head = _head_info(fetch, url)
    return _http_result(url, head, version=None)


def _http_result(url: str, head: dict, version: str | None) -> dict:
    size = head.get("size")
    updated = _normalize_http_date(head.get("last_modified") or "")
    final = head.get("url") or url
    if size is None and not updated:
        return _result(False, False, f"Could not read the size of {url}.", page_url=url, download_url=url)
    message = f"Current file {final}"
    if size is not None:
        message += f" is {size} bytes"
    if updated:
        message += f", updated {updated}"
    message += "."
    return _result(True, True, message, page_url=url, version=version, size=size, download_url=final, updated_at=updated or None)


def _head_info(fetch, url: str) -> dict:
    if fetch is default_fetch:
        try:
            return default_head(url)
        except Exception:  # noqa: BLE001
            payload = fetch(url)
            return payload if isinstance(payload, dict) else {}
    payload = fetch(url)
    if isinstance(payload, dict) and ("size" in payload or "last_modified" in payload or "Content-Length" in payload):
        size = payload.get("size")
        if size is None and str(payload.get("Content-Length") or "").isdigit():
            size = int(payload["Content-Length"])
        return {"size": size, "last_modified": payload.get("last_modified") or payload.get("Last-Modified") or "", "url": payload.get("url") or url}
    if isinstance(payload, dict) and payload.get("html"):
        return {"size": payload.get("size"), "last_modified": payload.get("last_modified") or "", "url": url}
    return {}


def _normalize_http_date(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        stamp = parsedate_to_datetime(text)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        return stamp.astimezone(UTC).replace(microsecond=0).isoformat()
    except (TypeError, ValueError, IndexError):
        return text


def _result(ok, live, message, *, page_url=None, version=None, size=None, download_url=None, updated_at=None, asset_name=None) -> dict:
    body = {
        "ok": ok,
        "live": live,
        "message": message,
        "page_url": page_url,
        "version": version,
        "size": size,
        "download_url": download_url,
        "updated_at": updated_at,
    }
    if asset_name:
        body["asset_name"] = asset_name
    return body


def _no_release(repo: str, message: str) -> dict:
    return _result(False, False, message, page_url=f"https://github.com/{repo}/releases")
