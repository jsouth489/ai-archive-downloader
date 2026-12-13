"""Copy-paste commands for PowerShell on Windows and sh on macOS and Linux.

Execution uses argv lists, not these strings. The catalog stores its own commands in PowerShell form,
so ``posix_text`` turns them into the sh form for macOS and Linux.
"""

from __future__ import annotations

import os
import re

from app.paths import ai_relative

SHELLS = ("powershell", "sh")
_AI_PATH = re.compile(r'"\$AI((?:\\[^"\\]*)*)"')


def default_shell(nt: bool | None = None) -> str:
    windows = os.name == "nt" if nt is None else nt
    return "powershell" if windows else "sh"


def posix_text(text: str) -> str:
    """A PowerShell catalog command in sh form: forward slashes under $AI, and curl in place of curl.exe."""
    out = _AI_PATH.sub(lambda match: '"$AI' + match.group(1).replace("\\", "/") + '"', text or "")
    return re.sub(r"\bcurl\.exe\b", "curl", out)


def _sh_quote(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def display_command(item: dict, base_dir: str, shell: str | None = None) -> str:
    shell = shell if shell in SHELLS else default_shell()
    text = _powershell_command(item, base_dir)
    if shell == "powershell":
        return text
    first, _, rest = text.partition("\n")
    if first.startswith("$AI = "):
        # The header line names the archive folder, so it is rebuilt rather than converted.
        text = "AI=" + _sh_quote(base_dir) + ("\n" + posix_text(rest) if rest else "")
    else:
        text = posix_text(text)
    if re.search(r"\b[\w-]+\.exe\b", text):
        text = "# This tool only runs on Windows. Run these lines on a Windows computer.\n" + text
    return text


def setup_text(text: str | None, base_dir: str, shell: str | None = None) -> str | None:
    """The catalog's first-run setup lines, with the archive folder filled in, for this computer's shell."""
    if not text:
        return text
    shell = shell if shell in SHELLS else default_shell()
    if shell == "powershell":
        return text.replace("{archive}", base_dir)
    lines = text.split("\n")
    out = []
    for line in lines:
        if line.startswith("$AI = "):
            out.append("AI=" + _sh_quote(base_dir))
        elif line.startswith("python -m "):
            out.append("python3 -m " + line[len("python -m "):])
        else:
            out.append(posix_text(line))
    return "\n".join(out)


def _powershell_command(item: dict, base_dir: str) -> str:
    header = f'$AI = "{base_dir}"'
    source = item.get("source_command")
    if source:
        return header + "\n" + source
    helper = item.get("helper_command")
    if helper:
        return header + "\n" + helper
    rel = item.get("relpath") or ""
    dest = ai_relative(rel) if rel else ""
    method = item.get("method")
    if method in {"hf_snapshot", "hf_files"}:
        parts = ["hf", "download", item["src"]]
        for pattern in item.get("include") or []:
            parts.extend(["--include", _ps_quote(pattern)])
        for pattern in item.get("exclude") or []:
            parts.extend(["--exclude", _ps_quote(pattern)])
        if item.get("pinned_revision"):
            parts.extend(["--revision", item["pinned_revision"]])
        parts.extend(["--local-dir", dest])
        return header + "\n" + " ".join(parts)
    if method == "git":
        url = git_clone_url(item["src"])
        pin = item.get("pinned_revision")
        checkout = f"\ngit -C {dest} checkout {pin}" if pin and dest else ""
        if dest:
            return header + f"\ngit clone {url} {dest}{checkout}\n# If that folder already has a checkout:\n# git -C {dest} pull --ff-only"
        return header + f"\ngit clone {url}"
    if method == "http" and item.get("download_url"):
        return header + f'\ncurl.exe -L -C - --create-dirs -o {dest} {item["download_url"]}'
    if method == "pip":
        packages = " ".join(item.get("packages") or [])
        return header + f"\npip download {packages} -d {dest}"
    if method == "docker" and item.get("docker_image"):
        image = item["docker_image"]
        return header + f"\ndocker pull {image}\ndocker save -o {dest} {image}"
    if method == "modelscope":
        return header + f"\nmodelscope download --model {item['src']} --local_dir {dest}"
    if method == "ollama":
        pull = str(item["src"]).removeprefix("library/")
        return header + f"\nollama pull {pull}\n# This app saves the blobs and manifest.json under {dest} without Ollama installed."
    if method == "manual":
        page = item.get("src") if str(item.get("src", "")).startswith("http") else "the vendor page in the catalog"
        return f"# Manual download. Open {page} and save the installer yourself."
    return header + "\n# No automatic command for this item."


def git_clone_url(src: str) -> str:
    if src.startswith("http://") or src.startswith("https://"):
        return src if src.endswith(".git") else src.rstrip("/") + ".git"
    return f"https://github.com/{src}.git"


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"
