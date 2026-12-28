"""Live version and size lookup for catalog items: Hugging Face, git, HTTP, Kiwix, and vendor pages."""

from __future__ import annotations

import json
import re
from datetime import UTC
from email.utils import parsedate_to_datetime
from fnmatch import fnmatch
from pathlib import Path
from urllib.parse import unquote, urlsplit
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
KIWIX_FILE = re.compile(r"^https://download\.kiwix\.org/zim/([^/\s]+)/([^/\s?#]+\.zim)$")
KIWIX_DATE = re.compile(r"_(\d{4}-\d{2})\.zim$", re.I)
ZIM_HREF = re.compile(r'href=["\']([^"\']+\.zim)["\']', re.I)
USER_AGENT = "offline-ai-archive/1.0"


def check_latest(item: dict, fetch=None, token: str | None = None) -> dict:
    """Return the newest upstream version, size, and last-updated time for one catalog item."""
    name = item.get("name") or ""
    if name in VENDOR_PAGES:
        page, message = VENDOR_PAGES[name]
        return _result(True, False, message, page_url=page, download_url=item.get("download_url"))
    repo = item.get("latest_repo")
    kind = item.get("latest_asset")
    if repo and kind in ASSET_RULES:
        return _github_asset(item, repo, kind, fetch)
    method = item.get("method") or ""
    try:
        if method in {"hf_snapshot", "hf_files"} or item.get("kind") == "hf":
            return _hf_latest(item, fetch, token)
        if method == "git":
            return _git_latest(item, fetch)
        if method == "http" or repo or _github_repo(item.get("download_url") or "") or _github_repo(item.get("src") or ""):
            return _http_latest(item, fetch)
        if method == "docker":
            return _docker_latest(item, fetch)
        if method == "pip":
            size = int(item.get("size_bytes_est") or 0) or None
            packages = ", ".join(item.get("packages") or []) or "the catalog packages"
            return _result(
                True,
                False,
                f"Wheel cache for {packages}. Catalog size is about {item.get('gb') or 0} GB.",
                size=size,
                download_url=item.get("download_url"),
            )
        if method == "manual":
            page = item.get("src") if str(item.get("src") or "").startswith("http") else item.get("download_url")
            return _result(
                True,
                False,
                "This installer is saved from the vendor page. Open that page for the current build, then copy the file into the archive.",
                page_url=page,
                size=int(item.get("size_bytes_est") or 0) or None,
            )
    except Exception as exc:  # noqa: BLE001 - a failed lookup still reports the catalog facts
        return _offline(item, exc)
    return _offline(item, None)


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


def _github_asset(item: dict, repo: str, kind: str, fetch) -> dict:
    try:
        releases = _fetch(fetch, f"https://api.github.com/repos/{repo}/releases?per_page=20")
    except Exception as exc:  # noqa: BLE001
        return _offline(item, exc)
    if isinstance(releases, dict) and releases.get("tag_name"):
        releases = [releases]
    if not isinstance(releases, list):
        return _no_release(repo, "GitHub did not return a release list.")
    rule = ASSET_RULES[kind]
    return _match_github_release(repo, releases, rule)


def _downloadable_asset(name: str) -> bool:
    return bool(name) and not str(name).lower().endswith((".txt", ".sha256", ".sig", ".asc"))


def _match_github_release(repo: str, releases: list, rule) -> dict:
    for release in releases:
        if not isinstance(release, dict):
            continue
        tag = release.get("tag_name") or ""
        if release.get("prerelease") or release.get("draft") or "rc" in tag.lower():
            continue
        for asset in release.get("assets") or []:
            asset_name = asset.get("name") or ""
            if rule(asset_name):
                updated = release.get("published_at") or release.get("created_at")
                return _result(
                    True,
                    True,
                    f"Latest stable {tag}: {asset_name} ({asset.get('size')} bytes).",
                    page_url=release.get("html_url"),
                    version=tag,
                    size=asset.get("size"),
                    download_url=asset.get("browser_download_url"),
                    last_updated=updated,
                    asset_name=asset_name,
                )
    return _no_release(repo, f"No matching stable asset was found for {repo}.")


def _hf_latest(item: dict, fetch, token: str | None) -> dict:
    repo = str(item.get("src") or "")
    if "/" not in repo or repo.startswith("http"):
        return _result(False, False, "This Hugging Face row has no repo id.", page_url=item.get("src"))
    root = hf_api_root(item)
    info = None
    try:
        info = _fetch(fetch, f"https://huggingface.co/api/{root}/{repo}?blobs=true", token)
    except Exception:  # noqa: BLE001
        info = None
    if not isinstance(info, dict):
        info = _fetch(fetch, f"https://huggingface.co/api/{root}/{repo}", token)
    if not isinstance(info, dict):
        return _offline(item, None)
    if info.get("gated") and not token:
        return _result(
            False,
            True,
            "This repo is gated. Paste a Hugging Face token, accept the license on the model page, then check again.",
            page_url=f"https://huggingface.co/{repo}",
            version=info.get("sha"),
            last_updated=info.get("lastModified") or info.get("last_modified"),
            needs_token=True,
        )
    size = _hf_size(item, info, fetch, token, root, repo)
    sha = info.get("sha") or ""
    updated = info.get("lastModified") or info.get("last_modified")
    label = sha[:12] if sha else (updated or "current")
    size_text = f"{size} bytes" if size else "size not published"
    return _result(
        True,
        True,
        f"Hugging Face {repo} is at {label}, {size_text}.",
        page_url=f"https://huggingface.co/{repo}",
        version=sha or updated,
        size=size,
        last_updated=updated,
        download_url=item.get("download_url") or f"https://huggingface.co/{repo}",
    )


def _hf_size(item: dict, info: dict, fetch, token: str | None, root: str, repo: str) -> int | None:
    include = list(item.get("include") or [])
    exclude = list(item.get("exclude") or [])
    siblings = [row for row in info.get("siblings") or [] if isinstance(row, dict)]
    if (include or exclude or item.get("method") == "hf_files") and any(row.get("size") for row in siblings):
        total = _sum_files(siblings, include, exclude)
        if total:
            return total
    if include or exclude or item.get("method") == "hf_files":
        try:
            tree = _fetch(fetch, f"https://huggingface.co/api/{root}/{repo}/tree/main?recursive=1", token)
        except Exception:  # noqa: BLE001
            tree = None
        if isinstance(tree, list):
            total = _sum_files(tree, include, exclude)
            if total:
                return total
    used = info.get("usedStorage") or info.get("used_storage")
    if used:
        return int(used)
    total = sum(int(row.get("size") or 0) for row in siblings)
    if total:
        return total
    estimated = int(item.get("size_bytes_est") or 0)
    return estimated or None


def _sum_files(files: list, include: list, exclude: list) -> int:
    total = 0
    for entry in files:
        if not isinstance(entry, dict) or entry.get("type") == "directory":
            continue
        path = entry.get("path") or entry.get("rfilename") or ""
        if not path:
            continue
        name = Path(path).name
        if include and not any(fnmatch(path, pattern) or fnmatch(name, pattern) for pattern in include):
            continue
        if exclude and any(fnmatch(path, pattern) or fnmatch(name, pattern) for pattern in exclude):
            continue
        total += int(entry.get("size") or (entry.get("lfs") or {}).get("size") or 0)
    return total


def _git_latest(item: dict, fetch) -> dict:
    repo = _github_repo(item.get("src") or "")
    if not repo:
        return _result(
            True,
            False,
            f"Git source {item.get('src')}. Catalog size is about {item.get('gb') or 0} GB.",
            page_url=_page_url(item),
            size=int(item.get("size_bytes_est") or 0) or None,
        )
    info = _fetch(fetch, f"https://api.github.com/repos/{repo}")
    if not isinstance(info, dict):
        return _offline(item, None)
    updated = info.get("pushed_at") or info.get("updated_at")
    version = info.get("default_branch") or "main"
    try:
        release = _fetch(fetch, f"https://api.github.com/repos/{repo}/releases/latest")
    except Exception:  # noqa: BLE001
        release = None
    if isinstance(release, dict) and release.get("tag_name") and not release.get("draft"):
        version = release.get("tag_name")
        updated = release.get("published_at") or updated
    size = int(item.get("size_bytes_est") or 0) or None
    return _result(
        True,
        True,
        f"GitHub {repo} is at {version}.",
        page_url=info.get("html_url") or f"https://github.com/{repo}",
        version=version,
        size=size,
        last_updated=updated,
    )


def _http_latest(item: dict, fetch) -> dict:
    url = str(item.get("download_url") or item.get("src") or "")
    if KIWIX_FILE.match(url):
        return _kiwix_latest(item, fetch, url)
    repo = str(item.get("latest_repo") or "") or _github_repo(item.get("src") or "") or _github_repo(url)
    version = None
    updated = None
    size = int(item.get("size_bytes_est") or 0) or None
    page = item.get("src") if str(item.get("src") or "").startswith("http") else url
    live = False
    if repo:
        filename = ""
        tag = ""
        match = RELEASE_DOWNLOAD.match(str(item.get("download_url") or ""))
        if match:
            tag = match.group(2)
            filename = unquote(match.group(3))
        try:
            releases = _fetch(fetch, f"https://api.github.com/repos/{repo}/releases?per_page=20")
        except Exception:  # noqa: BLE001
            releases = None
        if isinstance(releases, dict) and releases.get("tag_name"):
            releases = [releases]
        if isinstance(releases, list):
            rule = asset_name_pattern(filename, tag) if filename else _downloadable_asset
            matched = _match_github_release(repo, releases, rule)
            if matched.get("live"):
                return matched
        try:
            release = _fetch(fetch, f"https://api.github.com/repos/{repo}/releases/latest")
        except Exception:  # noqa: BLE001
            release = None
        if isinstance(release, dict) and release.get("tag_name"):
            live = True
            version = release.get("tag_name")
            updated = release.get("published_at") or release.get("created_at")
            page = release.get("html_url") or page
            for asset in release.get("assets") or []:
                asset_name = str(asset.get("name") or "")
                if filename and (asset_name == filename or asset_name_pattern(filename, tag)(asset_name)):
                    size = asset.get("size") or size
                    url = asset.get("browser_download_url") or url
                    break
    if str(url).startswith("https://") and not live:
        head = _head_info(fetch, url)
        if head.get("size") is not None or head.get("last_modified"):
            size = head.get("size") if head.get("size") is not None else size
            updated = _normalize_http_date(head.get("last_modified") or "") or updated
            url = head.get("url") or url
            live = True
    message = f"Download {url or item.get('name')}."
    if version:
        message = f"Latest GitHub release {version} for {repo}."
        if size:
            message += f" Size {size} bytes."
    elif live and size:
        message = f"Current file {url} is {size} bytes."
        if updated:
            message += f" Updated {updated}."
    return _result(True, live, message, page_url=page, version=version, size=size, download_url=url or None, last_updated=updated)


def _kiwix_latest(item: dict, fetch, url: str) -> dict:
    match = KIWIX_FILE.match(url)
    folder, filename = match.group(1), unquote(match.group(2))
    directory = f"https://download.kiwix.org/zim/{folder}/"
    listing = _fetch(fetch, directory)
    html = listing if isinstance(listing, str) else (listing.get("html") or listing.get("text") or "") if isinstance(listing, dict) else ""
    names = _zim_names(html, filename)
    newest = names[0] if names else filename
    newest_url = f"https://download.kiwix.org/zim/{folder}/{newest}"
    head = _head_info(fetch, newest_url)
    version = _kiwix_version(newest)
    size = head.get("size")
    updated = _normalize_http_date(head.get("last_modified") or "")
    message = f"Latest {newest}"
    if size:
        message += f" ({size} bytes)"
    message += "."
    return _result(True, True, message, page_url=directory, version=version, size=size, download_url=newest_url, last_updated=updated or None)


def _zim_names(html: str, current: str) -> list[str]:
    stem = KIWIX_DATE.sub("_*.zim", current)
    found = []
    for href in ZIM_HREF.findall(html or ""):
        name = unquote(href.rsplit("/", 1)[-1])
        if name == current or fnmatch(name, stem):
            found.append(name)
    dated = [(_kiwix_version(name), name) for name in found]
    dated.sort(reverse=True)
    return [name for _, name in dated]


def _kiwix_version(filename: str) -> str:
    match = KIWIX_DATE.search(filename or "")
    return match.group(1) if match else filename


def _head_info(fetch, url: str) -> dict:
    if fetch is None:
        try:
            return default_head(url)
        except Exception:  # noqa: BLE001
            payload = default_fetch(url)
            return payload if isinstance(payload, dict) else {}
    payload = _fetch(fetch, url)
    if isinstance(payload, dict) and ("size" in payload or "last_modified" in payload or "Content-Length" in payload):
        size = payload.get("size")
        if size is None and str(payload.get("Content-Length") or "").isdigit():
            size = int(payload["Content-Length"])
        return {"size": size, "last_modified": payload.get("last_modified") or payload.get("Last-Modified") or "", "url": payload.get("url") or url}
    if isinstance(payload, dict) and payload.get("html"):
        return {"size": payload.get("size"), "last_modified": payload.get("last_modified") or "", "url": url}
    return {}


def default_head(url: str) -> dict:
    request = Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})  # noqa: S310
    with urlopen(request, timeout=30) as response:  # noqa: S310  # nosec B310
        length = response.headers.get("Content-Length")
        modified = response.headers.get("Last-Modified") or ""
        final = response.geturl() or url
    size = int(length) if length and str(length).isdigit() else None
    return {"size": size, "last_modified": modified, "url": final}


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


def _docker_latest(item: dict, fetch) -> dict:
    image = item.get("docker_image") or item.get("src") or ""
    size = int(item.get("size_bytes_est") or 0) or None
    return _result(
        True,
        False,
        f"Docker image {image}. Catalog size is about {item.get('gb') or 0} GB.",
        page_url=_page_url(item),
        version=image,
        size=size,
    )


def _offline(item: dict, exc: Exception | None) -> dict:
    size = int(item.get("size_bytes_est") or 0) or None
    detail = f" Could not reach upstream ({exc.__class__.__name__})." if exc else ""
    return _result(
        True,
        False,
        f"Catalog lists {item.get('name') or item.get('id')} at about {item.get('gb') or 0} GB.{detail}",
        page_url=_page_url(item),
        size=size,
        download_url=item.get("download_url"),
        version=item.get("pinned_revision") or None,
    )


def _result(ok, live, message, **extra) -> dict:
    updated = extra.get("last_updated") or extra.get("updated_at")
    body = {
        "ok": ok,
        "live": live,
        "message": message,
        "page_url": extra.get("page_url"),
        "version": extra.get("version"),
        "size": extra.get("size"),
        "download_url": extra.get("download_url"),
        "last_updated": updated,
        "updated_at": updated,
        "needs_token": bool(extra.get("needs_token")),
        "token_url": "https://huggingface.co/settings/tokens" if extra.get("needs_token") else None,
    }
    if extra.get("asset_name"):
        body["asset_name"] = extra["asset_name"]
    return body


def _no_release(repo: str, message: str) -> dict:
    return _result(False, False, message, page_url=f"https://github.com/{repo}/releases")


def _fetch(fetch, url: str, token: str | None = None):
    getter = fetch or default_fetch
    try:
        return getter(url)
    except TypeError:
        return getter(url, token)


def default_fetch(url: str, token: str | None = None):
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json, application/json, text/html;q=0.8"}
    if token and "huggingface.co" in url:
        headers["Authorization"] = f"Bearer {token}"
        headers["Accept"] = "application/json"
    request = Request(url, headers=headers)  # noqa: S310 - fixed https URLs
    with urlopen(request, timeout=30) as response:  # noqa: S310  # nosec B310
        raw = response.read().decode("utf-8", errors="replace")
        headers_out = {key.lower(): value for key, value in response.headers.items()}
    try:
        return json.loads(raw)
    except ValueError:
        size = headers_out.get("content-length")
        return {
            "html": raw,
            "text": raw,
            "size": int(size) if size and str(size).isdigit() else None,
            "last_modified": headers_out.get("last-modified") or "",
            "url": url,
        }


def _github_repo(value: str) -> str:
    text = str(value or "").strip()
    if text.startswith("https://github.com/"):
        parts = urlsplit(text).path.strip("/").split("/")
        if len(parts) >= 2:
            return parts[0] + "/" + parts[1]
        return ""
    if text.count("/") == 1 and not text.startswith("http"):
        return text
    return ""


def _page_url(item: dict) -> str | None:
    src = str(item.get("src") or "")
    if src.startswith("http"):
        return src
    if item.get("method") in {"hf_snapshot", "hf_files"} and "/" in src:
        prefix = {"dataset": "datasets/", "space": "spaces/"}.get(item.get("repo_type") or "", "")
        return f"https://huggingface.co/{prefix}{src}"
    if item.get("method") == "git" and src.count("/") == 1:
        return f"https://github.com/{src}"
    return item.get("download_url")
