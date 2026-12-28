"""Before a download starts: licenses to accept, tools that are missing, and a FAT32 drive."""

from __future__ import annotations

from app.catalog import DONE_STATUSES, item_status
from app.fs_type import FAT_LIMIT_BYTES, file_system, is_fat

# The tools each download method runs. Optional tools are left out: their method has a fallback.
METHOD_TOOLS = {
    "hf_snapshot": ("hf",),
    "hf_files": ("hf",),
    "git": ("git",),
    "docker": ("docker",),
    "pip": (),
    "http": (),
}
TOOL_LABELS = {"hf": "Hugging Face downloader", "git": "Git", "git_lfs": "Git LFS", "docker": "Docker", "curl": "curl"}


def _page(item: dict) -> str:
    src = item.get("src") or ""
    if src.startswith("https://"):
        return src
    return f"https://huggingface.co/{src}" if "/" in src and not src.startswith("http") else ""


def setup_check(items: list[dict], records: dict, prereqs: dict, base_dir: str, fs_probe=file_system) -> dict:
    """What would stop or break these items, in the order a person would fix it."""
    todo = [item for item in items if item.get("method") != "manual" and item_status(item, records.get(item["id"])) not in DONE_STATUSES]
    needed: dict[str, list[str]] = {}
    for item in todo:
        for tool in METHOD_TOOLS.get(item.get("method") or "", ()):
            needed.setdefault(tool, []).append(item["id"])
        if item.get("method") == "git":
            needed.setdefault("git_lfs", []).append(item["id"])
    missing = []
    for tool, ids in needed.items():
        row = prereqs.get(tool) or {}
        if row.get("ok"):
            continue
        missing.append({
            "tool": tool,
            "label": TOOL_LABELS.get(tool, tool),
            "fix": row.get("fix") or "",
            "item_count": len(ids),
            # Git LFS only matters for repos that store files with it, so a missing copy is a warning.
            "required": tool != "git_lfs",
        })
    login = prereqs.get("hf_login") or {}
    gated = [
        {"id": item["id"], "name": item.get("name"), "page_url": _page(item)}
        for item in todo if item.get("gated")
    ]
    kind = fs_probe(base_dir)
    big = [item for item in todo if int(item.get("size_bytes_est") or 0) > FAT_LIMIT_BYTES]
    fat = is_fat(kind)
    problems = []
    for row in missing:
        if row["required"]:
            problems.append(f"{row['label']} is not installed. {row['item_count']} item(s) need it.")
    if gated and not login.get("ok"):
        problems.append(f"{len(gated)} item(s) are gated. Accept their terms on Hugging Face and sign in first, or they will fail.")
    if fat and big:
        problems.append(
            "The archive folder is on FAT32, which cannot hold a file over 4 GB. Large model files in this selection will fail there. Use exFAT or NTFS."
        )
    notes = []
    if gated and login.get("ok"):
        notes.append(f"{len(gated)} item(s) are gated. Make sure you accepted their terms on Hugging Face.")
    for row in missing:
        if not row["required"]:
            notes.append(f"{row['label']} is not installed. Git repos that store files with it will fail.")
    return {
        "ok": not problems,
        "problems": problems,
        "notes": notes,
        "missing_tools": missing,
        "gated": gated,
        "hf_login": bool(login.get("ok")),
        "token_url": "https://huggingface.co/settings/tokens",
        "file_system": kind,
        "fat32": fat,
        "item_count": len(todo),
    }
