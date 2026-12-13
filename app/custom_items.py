"""User-added repos, stored beside the app and mirrored onto the NAS.

``custom_items.json`` is gitignored. The NAS copy survives replacing the app folder.
"""

from __future__ import annotations

import threading
import uuid
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

from app.paths import join_path, sanitize_segment
from app.util import atomic_write_json, read_json


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


class CustomStore:
    def __init__(self, local_path: Path, base_dir: str, mirror: bool = True):
        self.local_path = Path(local_path)
        self.base_dir = base_dir
        # The archive copy is only read and written once the user has chosen a folder.
        self.mirror = mirror
        self.warning: str | None = None
        self._lock = threading.RLock()
        self.data = {"version": 1, "updated_at": _now(), "items": [], "packs": []}
        self.load()

    def remote_path(self) -> Path:
        return Path(join_path(self.base_dir, "custom_items.json"))

    def set_base(self, base_dir: str) -> None:
        with self._lock:
            self.base_dir = base_dir
            self.mirror = True
            self.load()

    def load(self) -> None:
        with self._lock:
            local = _safe_read(self.local_path)
            remote = _safe_read(self.remote_path()) if self.mirror else None
            chosen = _newer(local, remote)
            if chosen is None:
                self.data = {"version": 1, "updated_at": _now(), "items": [], "packs": []}
            else:
                chosen.setdefault("items", [])
                chosen.setdefault("packs", [])
                self.data = chosen
            self.warning = None

    def save(self) -> None:
        with self._lock:
            self.data["updated_at"] = _now()
            self.data["version"] = 1
            try:
                atomic_write_json(self.local_path, self.data)
            except OSError as exc:
                self.warning = f"Could not write {self.local_path.name}: {exc}"
            if not self.mirror:
                return
            try:
                atomic_write_json(self.remote_path(), self.data)
            except OSError as exc:
                extra = f"Could not mirror custom items to the archive: {exc}"
                self.warning = f"{self.warning} {extra}".strip() if self.warning else extra

    def items(self) -> list[dict]:
        with self._lock:
            return deepcopy(self.data["items"])

    def packs(self) -> list[dict]:
        with self._lock:
            return deepcopy(self.data["packs"])

    def get(self, item_id: str) -> dict | None:
        with self._lock:
            for item in self.data["items"]:
                if item["id"] == item_id:
                    return deepcopy(item)
            return None

    def add_pack(self, title: str, suite: int) -> dict:
        with self._lock:
            pack = {
                "id": "cp-" + uuid.uuid4().hex[:8],
                "title": title.strip(),
                "suite": int(suite),
                "custom": True,
                "giant": False,
            }
            self.data["packs"].append(pack)
            return deepcopy(pack)

    def add_item(self, item: dict) -> dict:
        with self._lock:
            self.data["items"].append(item)
            self.save()
            return deepcopy(item)

    def replace_item(self, item_id: str, item: dict) -> dict | None:
        with self._lock:
            for index, current in enumerate(self.data["items"]):
                if current["id"] == item_id:
                    self.data["items"][index] = item
                    self.save()
                    return deepcopy(item)
            return None

    def delete_item(self, item_id: str) -> bool:
        with self._lock:
            before = len(self.data["items"])
            self.data["items"] = [item for item in self.data["items"] if item["id"] != item_id]
            if len(self.data["items"]) == before:
                return False
            used = {item.get("pack_id") for item in self.data["items"]}
            self.data["packs"] = [
                pack for pack in self.data["packs"] if pack["id"] in used or not pack.get("custom")
            ]
            # Drop custom packs that no remaining item references.
            self.data["packs"] = [pack for pack in self.data["packs"] if pack["id"] in used]
            self.save()
            return True


def build_custom_item(payload: dict, suite_dir: str) -> dict:
    """Turn a save request into a catalog-shaped custom item."""
    method = payload["method"]
    src = (payload.get("src") or "").strip()
    include = [str(part) for part in (payload.get("include") or []) if str(part).strip()]
    files = payload.get("files") or []
    known = {}
    for entry in files:
        if isinstance(entry, dict) and entry.get("path"):
            try:
                known[str(entry["path"])] = int(entry.get("size") or 0)
            except (TypeError, ValueError):
                known[str(entry["path"])] = 0
    snapshot = int(payload.get("snapshot_bytes") or 0)
    if include and all(known.get(path, 0) > 0 for path in include):
        size_bytes = sum(known[path] for path in include)
        gb = size_bytes / 1_000_000_000
        if method in {"hf_snapshot", "hf_files"}:
            method = "hf_files"
    elif snapshot and method in {"hf_snapshot", "hf_files", "modelscope", "ollama"} and not include:
        size_bytes = snapshot
        gb = snapshot / 1_000_000_000
        if method in {"hf_snapshot", "hf_files"}:
            method = "hf_snapshot"
    else:
        gb = float(payload.get("gb") or 0)
        size_bytes = int(round(gb * 1_000_000_000))
    leaf_source = payload.get("leaf") or src.rstrip("/").split("/")[-1] or payload.get("name") or "custom"
    if include and len(include) == 1:
        leaf_source = f"{leaf_source}-{Path(include[0]).stem}"
    leaf = sanitize_segment(str(leaf_source), "custom-model")
    if method == "http":
        named = payload.get("file_name") or Path(str(payload.get("download_url") or src).split("?")[0]).name
        filename = sanitize_segment(str(named) or "download.bin", "download.bin")
        relpath = f"{suite_dir}/custom/{leaf}/{filename}"
    else:
        relpath = f"{suite_dir}/custom/{leaf}"
    item_id = payload.get("id") or ("custom-" + uuid.uuid4().hex[:12])
    now = _now()
    return {
        "id": item_id,
        "catalog_key": f"custom:{item_id}",
        "suite": int(payload["suite"]),
        "name": payload["name"].strip(),
        "src": src,
        "kind": payload.get("kind") or _kind_for(method),
        "license": payload.get("license") or "Unknown",
        "gb": round(gb, 4),
        "size_bytes_est": size_bytes,
        "tier": payload.get("tier") or "opt",
        "note": payload.get("note") or "Added from the Add Repo panel.",
        "include": include,
        "exclude": list(payload.get("exclude") or []),
        "leaf": leaf,
        "relpath": relpath,
        "download_url": payload.get("download_url"),
        "method": method,
        "started": False,
        "estimated": bool(payload.get("estimated")),
        "gated": bool(payload.get("gated")),
        "companion_group": None,
        "bundles_companions": False,
        "packages": list(payload.get("packages") or []),
        "docker_image": payload.get("docker_image"),
        "helper_command": None,
        "source_command": None,
        "custom": True,
        "category": payload.get("category") or "custom",
        "pack_id": payload.get("pack_id"),
        "page_url": payload.get("page_url"),
        "known_files": files[:2000],
        **_repo_type_field(payload, method),
        **_hardware_field(payload),
        **_source_field(payload, method),
        "created_at": payload.get("created_at") or now,
        "updated_at": now,
    }


def batch_identity(parsed) -> tuple[str, str, list[str]]:
    """Map a parsed paste line to the method, src, and include used for duplicate checks."""
    if parsed.kind == "hf":
        include = [parsed.preferred_file] if parsed.preferred_file else []
        method = "hf_files" if include else "hf_snapshot"
        src = {"dataset": f"datasets/{parsed.src}", "space": f"spaces/{parsed.src}"}.get(parsed.repo_type, parsed.src)
        return method, src, include
    if parsed.kind == "civitai":
        return "http", parsed.download_url or parsed.src, []
    if parsed.kind in {"git", "modelscope", "ollama"}:
        return parsed.kind, parsed.src, []
    return "http", parsed.download_url or parsed.src, []


def inspect_batch_lines(text: str, inspect, existing: list[dict]) -> list[dict]:
    """Classify pasted lines as valid, duplicate, or invalid. One repo or URL per line."""
    from app.metadata import MetadataError, parse_repo_input

    rows = []
    seen: set[tuple] = set()
    for index, raw in enumerate((text or "").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            parsed = parse_repo_input(line)
        except MetadataError as exc:
            rows.append({"line": index, "raw": line, "status": "invalid", "message": exc.message, "preview": None})
            continue
        method, src, include = batch_identity(parsed)
        key = (method, src, tuple(include))
        duplicate = find_duplicate(existing, method, src, include)
        if duplicate:
            rows.append(
                {
                    "line": index,
                    "raw": line,
                    "status": "duplicate",
                    "message": f"Already in the archive as {duplicate['name']}.",
                    "preview": None,
                    "duplicate_of": duplicate["id"],
                }
            )
            continue
        if key in seen:
            rows.append(
                {
                    "line": index,
                    "raw": line,
                    "status": "duplicate",
                    "message": "Repeated earlier in this batch.",
                    "preview": None,
                }
            )
            continue
        try:
            preview = inspect(line)
        except MetadataError as exc:
            rows.append({"line": index, "raw": line, "status": "invalid", "message": exc.message, "preview": None})
            continue
        seen.add(key)
        message = "Ready to save."
        if str((preview or {}).get("download_url") or "").startswith("http://"):
            message = "Ready to save. Plain http:// link: not protected in transit, and it may have no checksum."
        rows.append({"line": index, "raw": line, "status": "valid", "message": message, "preview": preview})
    return rows


def find_duplicate(items: list[dict], method: str, src: str, include: list[str]) -> dict | None:
    wanted = sorted(include)
    for item in items:
        if item.get("method") != method:
            continue
        item_src = item.get("src") or ""
        if item.get("repo_type") in {"dataset", "space"}:
            item_src = item["repo_type"] + "s/" + item_src
        if item_src != src:
            continue
        if sorted(item.get("include") or []) == wanted:
            return item
    return None


def _hardware_field(payload: dict) -> dict:
    """Keep only the plain values of an inspect hardware block."""
    raw = payload.get("hardware")
    if not isinstance(raw, dict):
        return {}
    kept: dict = {}
    for key in ("params_b", "vram_gb"):
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value < 100000:
            kept[key] = round(float(value), 2)
    quant = str(raw.get("quant") or "")[:24]
    if quant and all(ch.isalnum() or ch in "_-" for ch in quant):
        kept["quant"] = quant
    if not kept:
        return {}
    kept["source"] = str(raw.get("source") or "inspect")[:24]
    return {"hardware": kept}


def _source_field(payload: dict, method: str) -> dict:
    """A Civitai file keeps its source and the SHA256 Civitai published for it."""
    import re

    if method != "http" or payload.get("source") != "civitai":
        return {}
    sha = str(payload.get("sha256") or "").lower()
    return {"source": "civitai", **({"sha256": sha} if re.fullmatch(r"[a-f0-9]{64}", sha) else {})}


def _repo_type_field(payload: dict, method: str) -> dict:
    value = str(payload.get("repo_type") or "model")
    if method in {"hf_snapshot", "hf_files"} and value in {"dataset", "space"}:
        return {"repo_type": value}
    return {}


def _kind_for(method: str) -> str:
    if method in {"hf_snapshot", "hf_files"}:
        return "hf"
    if method == "git":
        return "gh"
    if method in {"modelscope", "ollama"}:
        return method
    return "web"


def _safe_read(path: Path) -> dict | None:
    try:
        return read_json(path)
    except (OSError, ValueError):
        return None


def _newer(local: dict | None, remote: dict | None) -> dict | None:
    if local and remote:
        return local if str(local.get("updated_at") or "") >= str(remote.get("updated_at") or "") else remote
    return local or remote
