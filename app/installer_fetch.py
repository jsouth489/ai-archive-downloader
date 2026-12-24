"""Download vendor installers that have a fixed link straight into 10-glue/installers.

The app only saves bytes and their hashes. It never runs, opens or unpacks an installer.
The catalog keeps these rows as manual, so ticking one off stays the user's call.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from email.message import Message
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import Request, urlopen

from app.dedupe import BackgroundJob
from app.paths import join_path
from app.toolchain import FOLDER_CAPTURE_IDS, INSTALLER_ROOT, SUMS_NAME

# Vendor links that do not change per user. Checked on the vendor pages on Dec 13, 2026.
# CUDA and the GPU driver are not here: NVIDIA builds those links per pick. Guided capture
# walks the user through the vendor page, then saves a pasted NVIDIA https link.
KNOWN_LINKS: dict[str, list[str]] = {
    "s10-003": [
        "https://www.python.org/ftp/python/3.14.11/python-3.14.11-amd64.exe",
        "https://www.python.org/ftp/python/3.15.3/python-3.15.3-amd64.exe",
    ],
    "s09-020": ["https://lmstudio.ai/download/latest/win32/x64"],
}
GUIDED_CAPTURE = {
    "s10-001": {
        "title": "CUDA Toolkit",
        "page": "https://developer.nvidia.com/cuda-downloads",
        "hosts": ("nvidia.com", "nvidia.cn"),
        "steps": [
            "Open the CUDA download page.",
            "Pick Windows, x86_64, and the local exe installer.",
            "Copy the download link NVIDIA gives you, or download the file and copy it in by path.",
            "Paste an https NVIDIA link below and use Download into archive, or copy the file you already downloaded.",
        ],
    },
    "s10-002": {
        "title": "NVIDIA GPU driver",
        "page": "https://www.nvidia.com/Download/index.aspx",
        "hosts": ("nvidia.com", "nvidia.cn"),
        "steps": [
            "Open the NVIDIA driver download page.",
            "Pick the driver for this computer's GPU and Windows version.",
            "Copy the download link, or download the file and copy it in by path.",
            "Paste an https NVIDIA link below and use Download into archive, or copy the file you already downloaded.",
        ],
    },
}
CAPTURE_META = "CAPTURE.json"
MAX_BYTES = 20 * 1024**3
CHUNK = 1024 * 1024
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ +()-]{0,199}$")


class InstallerFetchError(ValueError):
    pass


def links_for(item: dict, record: dict | None) -> list[str]:
    override = ((record or {}).get("url_override") or "").strip()
    if override:
        return [override]
    return list(KNOWN_LINKS.get(item.get("id") or "", []))


def guided_for(item_id: str) -> dict | None:
    row = GUIDED_CAPTURE.get(item_id)
    return dict(row) if row else None


def _host_allowed(url: str, hosts: tuple[str, ...]) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == name or host.endswith("." + name) for name in hosts)


def check_item(item: dict, record: dict | None) -> list[str]:
    if item.get("method") != "manual":
        raise InstallerFetchError("Only manual installers are fetched this way. The queue downloads the rest.")
    if item.get("id") in FOLDER_CAPTURE_IDS:
        raise InstallerFetchError("This one is a folder made by a layout command. Build it, then copy the folder in.")
    urls = links_for(item, record)
    guided = GUIDED_CAPTURE.get(item.get("id") or "")
    if not urls:
        if guided:
            raise InstallerFetchError("Paste the NVIDIA https download link first, then download it into the archive.")
        raise InstallerFetchError("This installer has no fixed download link. Download it by hand, then copy it into the archive.")
    for url in urls:
        if urlparse(url).scheme != "https":
            raise InstallerFetchError("Installers are fetched over https only.")
        if guided and not _host_allowed(url, tuple(guided["hosts"])):
            raise InstallerFetchError("CUDA and the GPU driver are fetched only from an NVIDIA https link.")
    return urls


def _file_name(response, url: str) -> str:
    disposition = response.headers.get("Content-Disposition") if response.headers is not None else None
    name = ""
    if disposition:
        message = Message()
        message["Content-Disposition"] = disposition
        name = message.get_filename() or ""
    if not name:
        name = unquote(urlparse(response.geturl() or url).path.rsplit("/", 1)[-1])
    name = os.path.basename(name.replace("\\", "/"))
    if not SAFE_NAME.match(name) or name in {".", ".."}:
        raise InstallerFetchError(f"The server gave a file name that is not safe to use: {name[:60]!r}")
    return name


def _length(response) -> int | None:
    value = response.headers.get("Content-Length") if response.headers is not None else None
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def fetch_one(url: str, folder: Path, cancel, progress=None, opener=urlopen) -> tuple[str, str, int]:
    """Save one installer under folder through a .partial. Returns (name, sha256, bytes)."""
    request = Request(url, headers={"User-Agent": "offline-ai-archive/1.0"})  # noqa: S310 - https checked by check_item
    with opener(request, timeout=60) as response:
        final = response.geturl() or url
        if urlparse(final).scheme != "https":
            raise InstallerFetchError("The download was sent to a plain http address, so it was stopped.")
        name = _file_name(response, url)
        expected = _length(response)
        if expected is not None and expected > MAX_BYTES:
            raise InstallerFetchError("That file is larger than 20 GB, which is not an installer this app expects.")
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / name
        partial = folder / (name + ".partial")
        digest = hashlib.sha256()
        size = 0
        try:
            with partial.open("wb") as out:
                while True:
                    if cancel.is_set():
                        raise InterruptedError
                    chunk = response.read(CHUNK)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise InstallerFetchError("That file is larger than 20 GB, which is not an installer this app expects.")
                    digest.update(chunk)
                    out.write(chunk)
                    if progress:
                        progress(name, size, expected)
                out.flush()
                os.fsync(out.fileno())
            if expected is not None and size != expected:
                raise InstallerFetchError(f"The download stopped early ({size} of {expected} bytes). Try again.")
            if size == 0:
                raise InstallerFetchError("The server sent an empty file.")
            os.replace(partial, dest)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
    return name, digest.hexdigest(), size


class InstallerFetchJob(BackgroundJob):
    name = "installer-fetch"

    def start(self, item: dict, urls: list[str], base_dir: str, on_done, *, opener=urlopen, background: bool = True) -> dict:
        item_id = item["id"]
        folder_rel = f"{INSTALLER_ROOT}/{item_id}"

        def work() -> dict:
            folder = Path(join_path(base_dir, folder_rel))
            rows = []
            for url in urls:
                self._set(current=url)
                name, sha, size = fetch_one(
                    url, folder, self._cancel, opener=opener,
                    progress=lambda n, done, total: self._set(file=n, bytes_done=done, bytes_total=total),
                )
                rows.append((name, sha, size))
            if len(rows) == 1:
                name, sha, size = rows[0]
                fields = {"captured_relpath": f"{folder_rel}/{name}", "captured_sha256": sha, "captured_bytes": size, "captured_files": 1}
            else:
                sums = "".join(f"{sha}  {name}\n" for name, sha, _ in rows)
                (folder / SUMS_NAME).write_text(sums, encoding="utf-8")
                fields = {
                    "captured_relpath": folder_rel,
                    "captured_sha256": hashlib.sha256(sums.encode("utf-8")).hexdigest(),
                    "captured_bytes": sum(size for _, _, size in rows),
                    "captured_files": len(rows),
                }
            fields["installer_sources"] = list(urls)
            meta = {
                "item_id": item_id,
                "sources": list(urls),
                "files": [{"name": n, "sha256": s, "bytes": b} for n, s, b in rows],
                "guided": bool(GUIDED_CAPTURE.get(item_id)),
            }
            (folder / CAPTURE_META).write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
            on_done(item_id, fields)
            return {"fields": fields, "files": meta["files"]}

        return self._launch({"item_id": item_id, "urls": list(urls)}, work, background)
