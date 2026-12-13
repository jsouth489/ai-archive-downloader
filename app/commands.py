"""Copy-paste PowerShell commands. Execution uses argv lists, not these strings."""

from __future__ import annotations

from app.paths import ai_relative


def display_command(item: dict, base_dir: str) -> str:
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
