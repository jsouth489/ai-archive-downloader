"""Load and invoke an archived GGUF during the air-gap smoke check.

The check reads each finished GGUF header, then asks llama.cpp or Ollama to load the
file and produce one token. When neither binary is installed, a mock runner still
proves the header is readable so standard CI stays fast. Files larger than the size
cap are header-checked only, so a drill never pulls a 30 GB model into RAM.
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


def mock_runner(path: Path) -> dict:
    header = read_gguf_header(path)
    if not header:
        return {"ok": False, "runner": "mock", "error": f"{path.name} is not a readable GGUF"}
    return {"ok": True, "runner": "mock", "output": "mock loaded", "header": header}


def _run(argv: list[str], timeout: float = INVOKE_TIMEOUT) -> tuple[int, str, str]:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603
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
    return {"ok": True, "runner": "llamacpp", "output": text.strip()[:500], "argv": argv}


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
        return {"ok": True, "runner": "ollama", "output": text.strip()[:500]}


def invoke_gguf(path: Path, *, which=None, runner=None, command_runner=None) -> dict:
    """Load and invoke one GGUF. Uses a mock runner when llama.cpp and Ollama are missing."""
    header = read_gguf_header(path)
    if not header:
        return {"ok": False, "runner": "header", "error": f"{path.name} is not a readable GGUF"}
    if runner is not None:
        return runner(path)
    runtime = find_runtime(which)
    if runtime is None:
        return mock_runner(path)
    kind, binary = runtime
    command_runner = command_runner or _run
    if kind == "llamacpp":
        return invoke_llamacpp(binary, path, runner=command_runner)
    return invoke_ollama(binary, path, runner=command_runner)


def check_gguf_run(base: str, items: list[dict], *, which=None, runner=None, command_runner=None) -> dict:
    from app.smoke import DONE, _check, _target

    problems: list[str] = []
    checked = 0
    invoked = 0
    skipped_large = 0
    used_runner = "none"
    cap = max_invoke_bytes()
    for row in items:
        if row.get("status") not in DONE:
            continue
        target = _target(base, row)
        if target is None:
            continue
        files = find_gguf_files(target) if target.is_dir() else ([target] if target.suffix.lower() == ".gguf" else [])
        for path in files:
            checked += 1
            header = read_gguf_header(path)
            if not header:
                problems.append(f"{row.get('id')}: {path.name} is not a readable GGUF")
                continue
            size = path.stat().st_size if path.is_file() else 0
            if size > cap:
                skipped_large += 1
                continue
            result = invoke_gguf(path, which=which, runner=runner, command_runner=command_runner)
            used_runner = result.get("runner") or used_runner
            invoked += 1
            if not result.get("ok"):
                problems.append(f"{row.get('id')}: {path.name} did not load ({result.get('error') or 'invoke failed'})")
    if checked == 0:
        detail = "no archived GGUF files"
    elif used_runner == "mock":
        detail = f"{invoked} invoked with the mock runner (llama.cpp and Ollama not installed)"
    elif skipped_large:
        detail = f"{invoked} invoked, {skipped_large} larger than the size cap (header only)"
    else:
        detail = f"{invoked} invoked with {used_runner}"
    return _check("gguf_run", problems, checked, detail)


def check_gguf_tree(root: str | Path, *, which=None, runner=None, command_runner=None) -> dict:
    """Same GGUF load-and-invoke check, walking a whole archive or mirror folder."""
    from app.smoke import _check

    problems: list[str] = []
    checked = 0
    invoked = 0
    used_runner = "none"
    cap = max_invoke_bytes()
    folder = Path(root)
    for path in find_gguf_files(folder):
        checked += 1
        header = read_gguf_header(path)
        rel = path.relative_to(folder).as_posix() if path.is_relative_to(folder) else path.name
        if not header:
            problems.append(f"{rel} is not a readable GGUF")
            continue
        size = path.stat().st_size if path.is_file() else 0
        if size > cap:
            continue
        result = invoke_gguf(path, which=which, runner=runner, command_runner=command_runner)
        used_runner = result.get("runner") or used_runner
        invoked += 1
        if not result.get("ok"):
            problems.append(f"{rel} did not load ({result.get('error') or 'invoke failed'})")
    if checked == 0:
        detail = "no archived GGUF files"
    elif used_runner == "mock":
        detail = f"{invoked} invoked with the mock runner (llama.cpp and Ollama not installed)"
    else:
        detail = f"{invoked} invoked with {used_runner}"
    return _check("gguf_run", problems, checked, detail)
