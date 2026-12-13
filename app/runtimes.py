"""Hand archived models to a local runtime without downloading anything.

Runnable files are found in archived items: GGUF files (split GGUF counts once, by its first
shard) and folders of safetensors weights with a config.json. Three hand-offs exist:

    Ollama     writes a Modelfile under the app's data folder (never inside the archive) and
               runs ``ollama create <name> -f <Modelfile>``. Ollama copies the weights into its
               own store, so this uses disk space where Ollama keeps its models.
    LM Studio  links the GGUF into LM Studio's models folder (~/.lmstudio/models by default,
               or the lmstudio_models_dir setting). A hard link is tried first, then a
               symbolic link. Nothing is ever copied.
    llama.cpp  returns the llama-server command line to run. Nothing runs.

Safetensors folders get a vLLM command line to run by hand.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from app.paths import join_path, resolve_under

DONE_STATUSES = frozenset({"completed", "on_nas"})
SKIP_DIRS = frozenset({".git", ".cache", "__pycache__", ".huggingface"})
MAX_SCAN_FILES = 20_000
SHARD_RE = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.IGNORECASE)
TARGETS = ("ollama", "lmstudio", "llamacpp")


def default_runner(argv: list[str], timeout: float = 1800) -> tuple[int, str, str]:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603
    except FileNotFoundError:
        return 127, "", f"{argv[0]} was not found."
    except subprocess.TimeoutExpired:
        return 124, "", f"{argv[0]} took longer than {int(timeout)} seconds."
    return done.returncode, done.stdout or "", done.stderr or ""


def default_lmstudio_dir() -> Path:
    return Path.home() / ".lmstudio" / "models"


def command_text(argv: list[str]) -> str:
    if sys.platform == "win32":
        return subprocess.list2cmdline(argv)
    return shlex.join(argv)


def ollama_name(text: str) -> str:
    """A model name Ollama accepts: lower case letters, digits, '.', '_' and '-'."""
    name = re.sub(r"[^a-z0-9._-]+", "-", (text or "").lower())
    name = re.sub(r"-{2,}", "-", name).strip("-._")
    return (name or "archived-model")[:80].rstrip("-._") or "archived-model"


def _folder_name(text: str, fallback: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", text or "").strip("-._")
    return name[:80] or fallback


def _is_projector(name: str) -> bool:
    lower = name.lower()
    return "mmproj" in lower or "projector" in lower


def scan_item(item: dict, base_dir: str) -> dict:
    """Runnable files in one item's folder, as paths relative to that folder."""
    try:
        root = Path(join_path(base_dir, item.get("relpath") or ""))
    except ValueError:
        return {"gguf": [], "projectors": [], "safetensors_dirs": []}
    if not (item.get("relpath") and root.is_dir()):
        return {"gguf": [], "projectors": [], "safetensors_dirs": []}
    gguf: list[dict] = []
    projectors: list[str] = []
    weight_dirs: list[str] = []
    seen = 0
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        rel_dir = Path(current).relative_to(root)
        names = sorted(files)
        seen += len(names)
        if seen > MAX_SCAN_FILES:
            break
        if "config.json" in names and any(name.endswith(".safetensors") for name in names):
            weight_dirs.append(rel_dir.as_posix() if str(rel_dir) != "." else ".")
        for name in names:
            if not name.lower().endswith(".gguf"):
                continue
            rel = (rel_dir / name).as_posix()
            if _is_projector(name):
                projectors.append(rel)
                continue
            shard = SHARD_RE.search(name)
            if shard and int(shard.group(1)) != 1:
                continue
            path = Path(current) / name
            shards = int(shard.group(2)) if shard else 1
            size = path.stat().st_size if path.is_file() else 0
            if shard:
                prefix = name[: shard.start()]
                size = sum((Path(current) / other).stat().st_size for other in names if other.startswith(prefix) and SHARD_RE.search(other))
            gguf.append({"file": rel, "shards": shards, "bytes": size})
    return {"gguf": gguf, "projectors": projectors, "safetensors_dirs": weight_dirs}


class Runtimes:
    def __init__(self, data_dir, base_dir_getter, settings_getter, runner=None, which=None):
        self.data_dir = Path(data_dir)
        self.base_dir_getter = base_dir_getter
        self.settings_getter = settings_getter
        self.runner = runner or default_runner
        self.which = which or shutil.which

    def lmstudio_dir(self) -> Path:
        configured = str((self.settings_getter() or {}).get("lmstudio_models_dir") or "").strip()
        return Path(configured).expanduser() if configured else default_lmstudio_dir()

    def detect(self) -> dict:
        lm_dir = self.lmstudio_dir()
        llama = self.which("llama-server") or self.which("llama-server.exe")
        return {
            "ollama": bool(self.which("ollama")),
            "lms": bool(self.which("lms")),
            "llama_server": bool(llama),
            "lmstudio_dir": str(lm_dir),
            "lmstudio_dir_exists": lm_dir.is_dir(),
        }

    def list(self, items: list[dict], records: dict) -> dict:
        base = self.base_dir_getter()
        rows = []
        for item in items:
            record = records.get(item["id"]) or {}
            if record.get("status") not in DONE_STATUSES and not record.get("on_nas"):
                continue
            found = scan_item(item, base)
            if not (found["gguf"] or found["safetensors_dirs"]):
                continue
            commands = []
            folder = Path(join_path(base, item.get("relpath") or ""))
            for rel in found["safetensors_dirs"]:
                path = folder if rel == "." else folder / rel
                commands.append({"dir": rel, "runtime": "vllm", "command": command_text(["vllm", "serve", str(path)])})
            rows.append({"id": item["id"], "name": item.get("name"), "maker": item.get("maker"), **found, "commands": commands})
        return {"runtimes": self.detect(), "items": rows}

    def _locate(self, item: dict, file: str) -> tuple[Path, dict]:
        base = self.base_dir_getter()
        found = scan_item(item, base)
        known = {row["file"]: row for row in found["gguf"]}
        if file not in known:
            raise HandoffError("That file is not a runnable GGUF in this item's folder.")
        folder = join_path(base, item.get("relpath") or "")
        try:
            path = Path(resolve_under(folder, file))
        except ValueError as exc:
            raise HandoffError("That file is outside this item's folder.") from exc
        if not path.is_file():
            raise HandoffError("That file is missing from the archive folder.")
        row = dict(known[file])
        row["projectors"] = found["projectors"]
        row["folder"] = folder
        return path, row

    def handoff(self, item: dict, file: str, target: str, name: str | None = None) -> dict:
        if target not in TARGETS:
            raise HandoffError("Target must be ollama, lmstudio or llamacpp.")
        path, row = self._locate(item, file)
        projector = None
        if row["projectors"]:
            try:
                projector = Path(resolve_under(row["folder"], row["projectors"][0]))
            except ValueError:
                projector = None
        if target == "llamacpp":
            argv = ["llama-server", "-m", str(path)]
            if projector:
                argv += ["--mmproj", str(projector)]
            return {
                "ok": True,
                "target": target,
                "ran": False,
                "command": command_text(argv),
                "argv": argv,
                "message": "Run this command to serve the model with llama.cpp. Nothing was started.",
            }
        if target == "ollama":
            return self._ollama(item, path, name)
        return self._lmstudio(item, path, row, projector)

    def _ollama(self, item: dict, path: Path, name: str | None) -> dict:
        model = ollama_name(name or path.name.rsplit(".", 1)[0].split("-00001-of-")[0])
        folder = self.data_dir / "runtimes" / _folder_name(item["id"], "item")
        folder.mkdir(parents=True, exist_ok=True)
        modelfile = folder / "Modelfile"
        source = path.resolve().as_posix()
        if any(ch in source for ch in '"\r\n'):
            # A Modelfile is line based, so such a path could add instructions of its own.
            raise HandoffError("This file's path has a quote or a line break, so it cannot go in an Ollama Modelfile. Rename the folder first.")
        value = f'"{source}"' if any(ch.isspace() for ch in source) else source
        modelfile.write_text(f"FROM {value}\n", encoding="utf-8")
        argv = ["ollama", "create", model, "-f", str(modelfile)]
        command = command_text(argv)
        if not self.which("ollama"):
            return {
                "ok": False,
                "target": "ollama",
                "ran": False,
                "name": model,
                "modelfile": str(modelfile),
                "command": command,
                "message": "Ollama was not found on this computer. Install it, then run this command.",
            }
        code, out, err = self.runner(argv)
        ok = code == 0
        tail = ((err or out) or "").strip().splitlines()[-5:]
        return {
            "ok": ok,
            "target": "ollama",
            "ran": True,
            "name": model,
            "modelfile": str(modelfile),
            "command": command,
            "exit_code": code,
            "output": "\n".join(tail),
            "message": (
                f"Added to Ollama as {model}. Run it with: ollama run {model}. Ollama keeps its own copy of the weights."
                if ok
                else "Ollama could not add the model. The output below says why."
            ),
        }

    def _lmstudio(self, item: dict, path: Path, row: dict, projector: Path | None) -> dict:
        root = self.lmstudio_dir()
        configured = bool(str((self.settings_getter() or {}).get("lmstudio_models_dir") or "").strip())
        if not root.is_dir() and not configured:
            raise HandoffError(
                f"LM Studio's models folder was not found at {root}. Open LM Studio once, or set its models folder in Settings."
            )
        publisher = _folder_name(item.get("maker") or "", "offline-ai-archive")
        model = _folder_name(item.get("leaf") or item.get("name") or "", _folder_name(item["id"], "model"))
        destination = root / publisher / model
        sources = [path]
        if row.get("shards", 1) > 1:
            prefix = SHARD_RE.split(path.name)[0]
            sources = sorted(p for p in path.parent.iterdir() if p.name.startswith(prefix) and SHARD_RE.search(p.name))
        if projector:
            sources.append(projector)
        destination.mkdir(parents=True, exist_ok=True)
        methods = set()
        linked = []
        for source in sources:
            target = destination / source.name
            method = _link(source, target)
            methods.add(method)
            linked.append(str(target))
        method = "hard link" if methods == {"hard link"} else ("already linked" if methods == {"already linked"} else ", ".join(sorted(methods)))
        return {
            "ok": True,
            "target": "lmstudio",
            "ran": False,
            "method": method,
            "linked": linked,
            "folder": str(destination),
            "message": f"Linked into LM Studio ({method}) at {destination}. It shows in LM Studio's model list. Nothing was copied.",
        }


def _link(source: Path, target: Path) -> str:
    if target.exists() or target.is_symlink():
        try:
            if target.samefile(source):
                return "already linked"
        except OSError:
            pass
        raise HandoffError(f"{target} already exists and is a different file, so it was left alone.")
    try:
        os.link(source, target)
        return "hard link"
    except OSError:
        pass
    try:
        os.symlink(source, target)
        return "symbolic link"
    except OSError as exc:
        raise HandoffError(
            "Could not link the file. A hard link needs the same drive, and a symbolic link on Windows needs Developer Mode. "
            f"({exc.__class__.__name__})"
        ) from exc


class HandoffError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message
