"""Parse a pasted repo and fetch Hugging Face, GitHub, ModelScope, Ollama, or file metadata."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

import httpx

_HF_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,96}/[A-Za-z0-9][A-Za-z0-9._-]{0,160}$")
_USER_AGENT = "offline-ai-archive/1.0 (local download manager)"


@dataclass
class ParsedInput:
    kind: str
    src: str
    page_url: str | None = None
    preferred_file: str | None = None
    download_url: str | None = None
    repo_type: str = "model"


class MetadataError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def parse_repo_input(raw: str) -> ParsedInput:
    text = (raw or "").strip().strip('"').strip("'")
    if not text or any(ch in text for ch in "\r\n\t"):
        raise MetadataError("Paste one Hugging Face repo, GitHub repo, or direct file URL.")
    lowered = text.lower()
    if lowered.startswith("file:") or lowered.startswith("javascript:") or lowered.startswith("data:"):
        raise MetadataError("Only http and https URLs, or a Hugging Face repo id, are accepted.")
    source = _parse_other_source(text)
    if source:
        return source
    if "://" not in text:
        if lowered.startswith(("datasets/", "spaces/")):
            return _parse_hf_url(text, "/" + text)
        if _HF_ID.fullmatch(text):
            return ParsedInput(kind="hf", src=text, page_url=f"https://huggingface.co/{text}")
        raise MetadataError("That does not look like a repo id. Example: org/new-model")
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise MetadataError("Only http and https URLs are accepted.")
    host = parsed.netloc.lower().split(":")[0]
    path = unquote(parsed.path or "")
    if host in {"huggingface.co", "hf.co"}:
        return _parse_hf_url(text, path)
    if host == "github.com":
        return _parse_github_url(text, path)
    return ParsedInput(kind="http", src=text, page_url=text, download_url=text.split("#")[0])


def _parse_other_source(text: str) -> ParsedInput | None:
    """Civitai, ModelScope and Ollama: civitai:123, modelscope:org/name, ollama:name:tag, library/name:tag, or their URLs."""
    from app.sources import civitai, modelscope, ollama
    from app.sources.multifile import SourceError

    lowered = text.lower()
    try:
        found = civitai.parse(text)
        if found:
            model, version = found
            download = f"https://civitai.com/api/download/models/{version}" if version and not model else None
            return ParsedInput(kind="civitai", src=f"{model}@{version}", page_url=civitai.page_url(model, version), download_url=download)
        if lowered.startswith("library/") and ":" in text and "://" not in text:
            text = "ollama:" + text
        repo = modelscope.parse(text)
        if repo:
            return ParsedInput(kind="modelscope", src=repo, page_url=f"https://modelscope.cn/models/{repo}")
        ref = ollama.parse(text)
        if ref:
            return ParsedInput(kind="ollama", src=ref, page_url="https://ollama.com/" + ref.removeprefix("library/"))
    except SourceError as exc:
        raise MetadataError(str(exc)) from exc
    return None


def _parse_hf_url(url: str, path: str) -> ParsedInput:
    parts = [part for part in path.split("/") if part]
    repo_type = "model"
    if parts and parts[0] in {"datasets", "spaces"}:
        repo_type = "dataset" if parts[0] == "datasets" else "space"
        parts = parts[1:]
    if len(parts) < 2:
        raise MetadataError("That Hugging Face URL does not include an org and repo.")
    repo = f"{parts[0]}/{parts[1]}"
    if not _HF_ID.fullmatch(repo):
        raise MetadataError("That Hugging Face repo id has unexpected characters.")
    preferred = None
    if len(parts) >= 5 and parts[2] in {"tree", "blob", "resolve"}:
        rest = "/".join(parts[4:])
        filename = rest.split("/")[-1] if rest else ""
        if rest and "." in filename:
            preferred = rest
    prefix = {"dataset": "datasets/", "space": "spaces/"}.get(repo_type, "")
    return ParsedInput(
        kind="hf",
        src=repo,
        page_url=f"https://huggingface.co/{prefix}{repo}",
        preferred_file=preferred,
        download_url=url if preferred and "/resolve/" in path else None,
        repo_type=repo_type,
    )


def _parse_github_url(url: str, path: str) -> ParsedInput:
    parts = [part for part in path.split("/") if part]
    if len(parts) < 2:
        raise MetadataError("That GitHub URL does not include an owner and repo.")
    owner, repo = parts[0], parts[1]
    if repo.endswith(".git"):
        repo = repo[: -len(".git")]
    src = f"{owner}/{repo}"
    if not _HF_ID.fullmatch(src):
        raise MetadataError("That GitHub repo id has unexpected characters.")
    if "/releases/download/" in path or "/releases/latest/download/" in path:
        return ParsedInput(kind="http", src=src, page_url=f"https://github.com/{src}", download_url=url.split("#")[0])
    return ParsedInput(kind="git", src=src, page_url=f"https://github.com/{src}")


class MetadataService:
    def __init__(self, hf_base: str, github_base: str, token_getter, client: httpx.Client | None = None, civitai_token_getter=None):
        self.civitai_token_getter = civitai_token_getter
        self.hf_base = hf_base.rstrip("/")
        self.github_base = github_base.rstrip("/")
        self.token_getter = token_getter
        self.client = client

    def inspect(self, raw: str) -> dict:
        from app.categories import suggest_category

        parsed = parse_repo_input(raw)
        if parsed.kind == "hf":
            result = self._inspect_hf(parsed)
        elif parsed.kind == "git":
            result = self._inspect_github(parsed)
        elif parsed.kind in {"modelscope", "ollama", "civitai"}:
            result = self._inspect_source(parsed)
        else:
            result = self._inspect_http(parsed)
        result["suggested_category"] = suggest_category(result)
        return result

    def _request(self, method: str, url: str, headers: dict) -> httpx.Response:
        owns = self.client is None
        client = self.client or httpx.Client(timeout=20.0, follow_redirects=True)
        try:
            return client.request(method, url, headers=headers)
        except httpx.HTTPError as exc:
            raise MetadataError(f"Could not reach the server: {exc.__class__.__name__}") from exc
        finally:
            if owns:
                client.close()

    def _source_json(self, url: str, headers: dict | None = None):
        """GET JSON from Civitai, ModelScope or the Ollama registry. The Hugging Face token is never sent there."""
        response = self._request("GET", url, {"User-Agent": _USER_AGENT, "Accept": "application/json", **(headers or {})})
        if response.status_code == 404:
            raise MetadataError("The source says that model was not found.")
        if response.status_code != 200:
            raise MetadataError(f"The source returned HTTP {response.status_code}.")
        try:
            return response.json()
        except ValueError as exc:
            raise MetadataError("The source returned a response that was not JSON.") from exc

    def _inspect_source(self, parsed: ParsedInput) -> dict:
        from app.sources import civitai, modelscope, ollama
        from app.sources.multifile import SourceError

        try:
            if parsed.kind == "civitai":
                model, _, version = parsed.src.partition("@")
                token = self.civitai_token_getter() if self.civitai_token_getter else None
                auth = {"Authorization": f"Bearer {token}"} if token else {}
                return civitai.inspect(model, version, lambda url: self._source_json(url, auth))
            if parsed.kind == "modelscope":
                return modelscope.inspect(parsed.src, self._source_json)
            return ollama.inspect(parsed.src, self._source_json)
        except SourceError as exc:
            raise MetadataError(str(exc)) from exc

    def _hf_headers(self) -> dict:
        headers = {"User-Agent": _USER_AGENT, "Accept": "application/json"}
        token = self.token_getter() if self.token_getter else None
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _inspect_hf(self, parsed: ParsedInput) -> dict:
        headers = self._hf_headers()
        root = {"dataset": "datasets", "space": "spaces"}.get(parsed.repo_type, "models")
        model_url = f"{self.hf_base}/api/{root}/{parsed.src}"
        response = self._request("GET", model_url, headers)
        if response.status_code == 404:
            raise MetadataError(f"Hugging Face repo {parsed.src} was not found.")
        gated_guess = response.status_code in {401, 403}
        model = {}
        if response.status_code == 200:
            try:
                model = response.json()
            except ValueError as exc:
                raise MetadataError("Hugging Face returned a response that was not JSON.") from exc
        elif gated_guess:
            model = {"gated": True, "id": parsed.src}
        else:
            raise MetadataError(f"Hugging Face returned HTTP {response.status_code} for {parsed.src}.")
        files = self._hf_files(parsed.src, headers, model, root)
        card = model.get("cardData") or {}
        license_name = card.get("license") or _license_tag(model.get("tags") or []) or "Unknown"
        gated_value = model.get("gated")
        gated = gated_guess or (bool(gated_value) and str(gated_value).lower() not in {"false", "0", "none"})
        used = int(model.get("usedStorage") or 0)
        file_sum = sum(int(entry.get("size") or 0) for entry in files)
        snapshot = used or file_sum
        name = card.get("pretty_name") or card.get("model_name") or parsed.src.split("/")[-1]
        warnings = []
        if gated:
            warnings.append("This repo is gated. Accept the terms on Hugging Face and set a token, or run hf auth login.")
        if response.status_code in {401, 403}:
            warnings.append("The file list could not be read yet. Set a token and inspect again.")
        default_note = {"dataset": "Hugging Face dataset", "space": "Hugging Face Space (app source code)"}.get(parsed.repo_type, "Hugging Face snapshot")
        space_note = f"Hugging Face Space ({model.get('sdk')})" if parsed.repo_type == "space" and model.get("sdk") else ""
        from app.hardware import from_inspect

        hardware = from_inspect(model, str(name), files, snapshot / 1e9) if parsed.repo_type == "model" else {}
        return {
            "ok": True,
            "kind": "hf",
            "method": "hf_files" if parsed.preferred_file else "hf_snapshot",
            "src": parsed.src,
            "name": str(name),
            "license": str(license_name),
            "gated": gated,
            "snapshot_bytes": snapshot,
            "gb": round(snapshot / 1_000_000_000, 4) if snapshot else 0,
            "estimated": used == 0,
            "files": files,
            "preferred_file": parsed.preferred_file,
            "page_url": parsed.page_url,
            "download_url": parsed.download_url,
            "note": model.get("pipeline_tag") or space_note or default_note,
            "warnings": warnings,
            "repo_type": parsed.repo_type,
            "hardware": hardware,
        }

    def _hf_files(self, repo: str, headers: dict, model: dict, root: str = "models") -> list[dict]:
        tree_url = f"{self.hf_base}/api/{root}/{repo}/tree/main?recursive=1"
        try:
            response = self._request("GET", tree_url, headers)
        except MetadataError:
            response = None
        files = []
        if response is not None and response.status_code == 200:
            try:
                payload = response.json()
            except ValueError:
                payload = None
            if isinstance(payload, list):
                for entry in payload:
                    if not isinstance(entry, dict) or entry.get("type") == "directory":
                        continue
                    path = entry.get("path") or entry.get("rfilename")
                    if not path:
                        continue
                    size = entry.get("size")
                    if size is None and isinstance(entry.get("lfs"), dict):
                        size = entry["lfs"].get("size")
                    files.append(_file_row(str(path), size))
        if files:
            return files
        for sibling in model.get("siblings") or []:
            if not isinstance(sibling, dict):
                continue
            path = sibling.get("rfilename")
            if not path:
                continue
            size = sibling.get("size")
            if size is None and isinstance(sibling.get("lfs"), dict):
                size = sibling["lfs"].get("size")
            files.append(_file_row(str(path), size))
        return files

    def _inspect_github(self, parsed: ParsedInput) -> dict:
        url = f"{self.github_base}/repos/{parsed.src}"
        headers = {"User-Agent": _USER_AGENT, "Accept": "application/vnd.github+json"}
        response = self._request("GET", url, headers)
        if response.status_code == 404:
            raise MetadataError(f"GitHub repo {parsed.src} was not found.")
        if response.status_code != 200:
            raise MetadataError(f"GitHub returned HTTP {response.status_code} for {parsed.src}.")
        try:
            payload = response.json()
        except ValueError as exc:
            raise MetadataError("GitHub returned a response that was not JSON.") from exc
        license_info = payload.get("license") or {}
        license_name = license_info.get("spdx_id") or "Unknown"
        if license_name == "NOASSERTION":
            license_name = "Unknown"
        size_bytes = int(payload.get("size") or 0) * 1024
        description = payload.get("description") or "GitHub source repository."
        assets, release_tag = self._github_release_assets(parsed.src, headers)
        warnings = ["GitHub reports git object size, not a release-asset size."]
        if assets:
            warnings.append(
                f"The latest release ({release_tag}) has {len(assets)} file(s). "
                "Pick one to save it as a direct download, or keep Clone to copy the source."
            )
        return {
            "ok": True,
            "kind": "git",
            "method": "git",
            "src": parsed.src,
            "name": payload.get("name") or parsed.src.split("/")[-1],
            "license": license_name,
            "gated": False,
            "snapshot_bytes": size_bytes,
            "gb": round(size_bytes / 1_000_000_000, 4) if size_bytes else 0,
            "estimated": True,
            "files": assets,
            "preferred_file": None,
            "page_url": payload.get("html_url") or parsed.page_url,
            "download_url": None,
            "note": f"{description} GitHub's size figure is the git data size, so treat it as an estimate.",
            "warnings": warnings,
            "repo_type": "model",
            "release_tag": release_tag,
        }

    def _github_release_assets(self, src: str, headers: dict) -> tuple[list[dict], str | None]:
        """Files attached to the latest release. A repo with no release returns none."""
        try:
            response = self._request("GET", f"{self.github_base}/repos/{src}/releases/latest", headers)
        except MetadataError:
            return [], None
        if response.status_code != 200:
            return [], None
        try:
            payload = response.json()
        except ValueError:
            return [], None
        if not isinstance(payload, dict):
            return [], None
        tag = str(payload.get("tag_name") or "") or None
        prefix = f"https://github.com/{src}/releases/download/"
        assets = []
        for entry in payload.get("assets") or []:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "")
            url = str(entry.get("browser_download_url") or "")
            # Only GitHub's own download links for this repo. Anything else is not saved from here.
            if not name or not url.startswith(prefix):
                continue
            row = _file_row(name, entry.get("size"))
            row["url"] = url
            row["asset"] = True
            assets.append(row)
        return assets, tag

    def _inspect_http(self, parsed: ParsedInput) -> dict:
        url = parsed.download_url or parsed.src
        headers = {"User-Agent": _USER_AGENT}
        response = self._request("HEAD", url, headers)
        if response.status_code >= 400 or "content-length" not in {key.lower() for key in response.headers}:
            range_headers = dict(headers)
            range_headers["Range"] = "bytes=0-0"
            response = self._request("GET", url, range_headers)
        if response.status_code >= 400:
            raise MetadataError(f"The file URL returned HTTP {response.status_code}.")
        size = _content_size(response)
        name = PathName(url)
        return {
            "ok": True,
            "kind": "http",
            "method": "http",
            "src": url,
            "name": name,
            "license": "Unknown",
            "gated": False,
            "snapshot_bytes": size or 0,
            "gb": round((size or 0) / 1_000_000_000, 4),
            "estimated": size is None,
            "files": [{"path": name, "size": size or 0, "gguf": name.lower().endswith(".gguf")}],
            "preferred_file": name,
            "page_url": url,
            "download_url": url,
            "note": "Direct file download.",
            "warnings": _http_warnings(url, size),
        }


def _http_warnings(url: str, size) -> list[str]:
    warnings = []
    if url.startswith("http://"):
        warnings.append("This is a plain http:// link, so the file is not protected in transit and may have no checksum.")
    if size is None:
        warnings.append("The server did not report a file size.")
    return warnings


def _license_tag(tags: list) -> str | None:
    for tag in tags:
        if isinstance(tag, str) and tag.startswith("license:"):
            return tag.split(":", 1)[1]
    return None


def _file_row(path: str, size) -> dict:
    try:
        numeric = int(size or 0)
    except (TypeError, ValueError):
        numeric = 0
    return {"path": path, "size": numeric, "gguf": path.lower().endswith(".gguf")}


def _content_size(response: httpx.Response) -> int | None:
    content_range = response.headers.get("content-range")
    if content_range and "/" in content_range:
        total = content_range.rsplit("/", 1)[-1]
        if total.isdigit():
            return int(total)
    length = response.headers.get("content-length")
    if length and length.isdigit():
        # A ranged GET of 1 byte reports 1 in content-length. Prefer content-range above.
        if response.status_code == 206:
            return None
        return int(length)
    return None


def PathName(url: str) -> str:
    path = unquote(urlparse(url).path)
    name = path.rstrip("/").split("/")[-1] or "download.bin"
    return name.split("?")[0]
