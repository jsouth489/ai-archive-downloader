"""Load and invoke an archived GGUF during the air-gap smoke check.

The check reads each finished GGUF header, then asks llama.cpp or Ollama to load the
file and produce one token. When neither binary is installed, or a file is larger than
the size cap (so a drill never pulls a 30 GB model into RAM), only the header is read.
That proves the file is a GGUF and nothing more, so the check then says "not tested" or
"partly tested" and never plain PASS.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from app.hardware import read_gguf_header
from app.runtimes import SHARD_RE, SKIP_DIRS, _is_projector

DEFAULT_MAX_BYTES = 256 * 1024 * 1024
INVOKE_TIMEOUT = 60


def max_invoke_bytes() -> int:
    raw = os.environ.get("AI_ARCHIVE_SMOKE_GGUF_MAX_MB")
    if raw:
        try:
            return max(1, int(raw)) * 1024 * 1024
        except ValueError:
            pass
    return DEFAULT_MAX_BYTES


def find_gguf_files(root: Path) -> list[Path]:
    found: list[Path] = []
    if not root.is_dir():
        return found
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            if not name.lower().endswith(".gguf") or _is_projector(name):
                continue
            shard = SHARD_RE.search(name)
            if shard and int(shard.group(1)) != 1:
                continue
            found.append(Path(current) / name)
    return found


def find_runtime(which=None) -> tuple[str, str] | None:
    which = which or shutil.which
    for name in ("llama-cli", "llama-cli.exe", "llama", "llama.exe"):
        path = which(name)
        if path:
            return "llamacpp", path
    path = which("ollama") or which("ollama.exe")
    if path:
        return "ollama", path
    return None


def header_only(path: Path) -> dict:
    """What can be said with no runtime installed: the header reads. The model was not loaded."""
    header = read_gguf_header(path)
    if not header:
        return {"ok": False, "loaded": False, "runner": "header", "error": f"{path.name} is not a readable GGUF"}
    return {"ok": True, "loaded": False, "runner": "header", "output": "", "header": header}


def _run(argv: list[str], timeout: float = INVOKE_TIMEOUT) -> tuple[int, str, str]:
    try:
        # No keyboard: a runtime that opens a chat prompt must end, not wait for the timeout.
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603
    except FileNotFoundError:
        return 127, "", f"{argv[0]} was not found."
    except subprocess.TimeoutExpired:
        return 124, "", f"{argv[0]} took longer than {int(timeout)} seconds."
    return done.returncode, done.stdout or "", done.stderr or ""


def invoke_llamacpp(binary: str, path: Path, runner=_run) -> dict:
    argv = [binary, "-m", str(path), "-p", "offline", "-n", "1", "-c", "64", "--no-display-prompt"]
    code, out, err = runner(argv)
    text = (out or "") + (err or "")
    if code != 0:
        return {"ok": False, "runner": "llamacpp", "error": text.strip() or f"exit {code}", "argv": argv}
    return {"ok": True, "loaded": True, "runner": "llamacpp", "output": text.strip()[:500], "argv": argv}


def invoke_ollama(binary: str, path: Path, runner=_run) -> dict:
    with tempfile.TemporaryDirectory(prefix="archive-gguf-") as folder:
        modelfile = Path(folder) / "Modelfile"
        source = path.resolve().as_posix()
        if any(ch in source for ch in '"\r\n'):
            return {"ok": False, "runner": "ollama", "error": "The GGUF path cannot go in a Modelfile."}
        value = f'"{source}"' if any(ch.isspace() for ch in source) else source
        modelfile.write_text(f"FROM {value}\n", encoding="utf-8")
        name = "archive-smoke-gguf"
        code, out, err = runner([binary, "create", name, "-f", str(modelfile)])
        if code != 0:
            return {"ok": False, "runner": "ollama", "error": ((out or "") + (err or "")).strip() or f"exit {code}"}
        code, out, err = runner([binary, "run", name, "offline"])
        runner([binary, "rm", name])
        text = (out or "") + (err or "")
        if code != 0:
            return {"ok": False, "runner": "ollama", "error": text.strip() or f"exit {code}"}
        return {"ok": True, "loaded": True, "runner": "ollama", "output": text.strip()[:500]}


def invoke_gguf(path: Path, *, which=None, runner=None, command_runner=None) -> dict:
    """Load and invoke one GGUF. Reads only the header when llama.cpp and Ollama are missing."""
    header = read_gguf_header(path)
    if not header:
        return {"ok": False, "loaded": False, "runner": "header", "error": f"{path.name} is not a readable GGUF"}
    if runner is not None:
        return runner(path)
    runtime = find_runtime(which)
    if runtime is None:
        return header_only(path)
    kind, binary = runtime
    command_runner = command_runner or _run
    if kind == "llamacpp":
        return invoke_llamacpp(binary, path, runner=command_runner)
    return invoke_ollama(binary, path, runner=command_runner)


def _check_files(files: list[tuple[str, Path]], *, which=None, runner=None, command_runner=None) -> dict:
    """One check over (label, path) pairs. Counts files that loaded apart from files only read."""
    from app.smoke import _check

    problems: list[str] = []
    loaded = no_runtime = too_large = 0
    used_runner = ""
    cap = max_invoke_bytes()
    for label, path in files:
        if not read_gguf_header(path):
            problems.append(f"{label} is not a readable GGUF")
            continue
        if path.stat().st_size > cap:
            too_large += 1
            continue
        result = invoke_gguf(path, which=which, runner=runner, command_runner=command_runner)
        if not result.get("ok"):
            problems.append(f"{label} did not load ({result.get('error') or 'invoke failed'})")
        elif result.get("loaded", True):
            loaded += 1
            used_runner = str(result.get("runner") or used_runner)
        else:
            no_runtime += 1
    if not files:
        return _check("gguf_run", problems, 0, "no archived GGUF files")
    parts = []
    if loaded:
        parts.append(f"{loaded} loaded with {used_runner}")
    if no_runtime:
        parts.append(f"{no_runtime} header only, not loaded (llama.cpp and Ollama are not installed)")
    if too_large:
        parts.append(f"{too_large} header only, not loaded (larger than the {cap // (1024 * 1024)} MB limit, see AI_ARCHIVE_SMOKE_GGUF_MAX_MB)")
    return {**_check("gguf_run", problems, len(files), "; ".join(parts), untested=no_runtime + too_large), "loaded": loaded}


def check_gguf_run(base: str, items: list[dict], *, which=None, runner=None, command_runner=None) -> dict:
    from app.smoke import DONE, _target

    files: list[tuple[str, Path]] = []
    for row in items:
        if row.get("status") not in DONE:
            continue
        target = _target(base, row)
        if target is None:
            continue
        found = find_gguf_files(target) if target.is_dir() else ([target] if target.suffix.lower() == ".gguf" else [])
        files.extend((f"{row.get('id')}: {path.name}", path) for path in found)
    return _check_files(files, which=which, runner=runner, command_runner=command_runner)


def check_gguf_tree(root: str | Path, *, which=None, runner=None, command_runner=None) -> dict:
    """Same GGUF load-and-invoke check, walking a whole archive or mirror folder."""
    folder = Path(root)
    files = [(path.relative_to(folder).as_posix(), path) for path in find_gguf_files(folder)]
    return _check_files(files, which=which, runner=runner, command_runner=command_runner)
