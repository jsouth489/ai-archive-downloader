"""Offline smoke check for the air-gap drill.

Runs only local checks against the archive folder, so it can run with the network off:
the manifest's SHA256 and sizes, no Git LFS pointers left in git work trees, wheel
folders that match their WHEELS.lock.json, Docker image tars that are real tars with a
recorded digest, manual installers that were captured, and archived GGUF files that
load and invoke in llama.cpp or Ollama. A model that nothing could load here is reported
as not tested, never as a pass. It opens no socket.
"""

from __future__ import annotations

import json
import tarfile
from datetime import UTC, datetime
from pathlib import Path

from app.downloaders import lfs_pointer_files
from app.manifest import MANIFEST_NAME, verify_manifest
from app.paths import join_path
from app.util import atomic_write_json

REPORT_NAME = "smoke-report.json"
DONE = {"completed", "on_nas"}


def _check(name: str, problems: list[str], checked: int, detail: str = "", untested: int = 0) -> dict:
    """One check's result. "ok" means nothing failed; "state" also says when something was not really tested."""
    if problems:
        state = "fail"
    elif untested:
        state = "not tested" if untested >= checked else "partly tested"
    else:
        state = "pass"
    return {
        "name": name,
        "ok": not problems,
        "state": state,
        "checked": checked,
        "untested": untested,
        "problems": problems[:200],
        "problem_count": len(problems),
        "detail": detail,
    }


def closing_line(checks: list[dict]) -> str:
    if not all(check["ok"] for check in checks):
        return "Fix the failures above before you disconnect the network."
    untested = [check for check in checks if check.get("untested")]
    if untested:
        count = sum(check["untested"] for check in untested)
        return f"Nothing failed, but {count} archived model(s) were not loaded here, so this does not show that they run."
    return "Archive is consistent."


def _items(base: str) -> list[dict]:
    try:
        data = json.loads(Path(join_path(base, MANIFEST_NAME)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [row for row in data.get("items") or [] if isinstance(row, dict)]


def _target(base: str, row: dict) -> Path | None:
    rel = str(row.get("relpath") or "")
    if not rel or rel.startswith(("/", "\\")) or ".." in rel.replace("\\", "/").split("/"):
        return None
    return Path(join_path(base, rel))


def check_manifest(base: str) -> dict:
    try:
        result = verify_manifest(base)
    except FileNotFoundError as exc:
        return _check("manifest", [str(exc)], 0)
    problems = [f"{row['status']}: {row['path']}" for row in result["files"] if row["status"] != "pass"]
    return _check("manifest", problems, result["checked"], f"{result['passed']} of {result['checked']} files match")


def check_lfs(base: str, items: list[dict]) -> dict:
    problems, checked = [], 0
    for row in items:
        if row.get("method") != "git" or row.get("status") not in DONE:
            continue
        target = _target(base, row)
        if target is None or not target.is_dir():
            continue
        checked += 1
        for name in lfs_pointer_files(target):
            problems.append(f"{row['id']}: {name} is still a Git LFS pointer")
    return _check("lfs_pointers", problems, checked)


def check_wheels(base: str, items: list[dict]) -> dict:
    from app.wheels import LOCK_NAME, check_lock

    problems, checked = [], 0
    for row in items:
        if row.get("method") != "pip" or row.get("status") not in DONE:
            continue
        target = _target(base, row)
        if target is None or not target.is_dir():
            continue
        checked += 1
        if not (target / LOCK_NAME).is_file():
            problems.append(f"{row['id']}: no {LOCK_NAME}, so the wheels cannot be checked")
            continue
        result = check_lock(target)
        for name in result.get("missing") or []:
            problems.append(f"{row['id']}: {name} is missing")
        for name in result.get("changed") or []:
            problems.append(f"{row['id']}: {name} does not match the lock")
        if result.get("error"):
            problems.append(f"{row['id']}: {result['error']}")
    return _check("wheel_locks", problems, checked)


def _tar_names(path: Path) -> set[str]:
    try:
        with tarfile.open(path, "r:*") as archive:
            return {member.name.lstrip("./") for member in archive.getmembers()[:5000]}
    except (OSError, tarfile.TarError, EOFError):
        return set()


def check_docker(base: str, items: list[dict]) -> dict:
    problems, checked = [], 0
    for row in items:
        if row.get("method") != "docker" or row.get("status") not in DONE:
            continue
        target = _target(base, row)
        checked += 1
        if target is None or not target.is_file() or target.stat().st_size == 0:
            problems.append(f"{row['id']}: the image tar is missing or empty")
            continue
        names = _tar_names(target)
        if not names & {"manifest.json", "index.json"}:
            problems.append(f"{row['id']}: the file is not a docker save tar")
        digest = str(row.get("pinned_revision") or row.get("resolved_revision") or "")
        if not digest.startswith("sha256:"):
            problems.append(f"{row['id']}: no image digest is recorded, so docker load cannot be matched to a source")
    return _check("docker_tars", problems, checked)


def check_installers(items: list[dict]) -> dict:
    problems, checked = [], 0
    for row in items:
        if row.get("method") != "manual":
            continue
        checked += 1
        if not row.get("files"):
            problems.append(f"{row['id']}: the installer has not been captured into the archive")
    return _check("installers", problems, checked)


def run_smoke(base: str, report_dir: str | Path | None = None, *, gguf_which=None, gguf_runner=None) -> dict:
    """Every check, then an overall ok. Writes smoke-report.json only when report_dir is given."""
    if not Path(base).is_dir():
        raise FileNotFoundError(f"The archive folder {base} does not exist.")
    items = _items(base)
    from app.gguf_smoke import check_gguf_run

    checks = [
        check_manifest(base),
        check_lfs(base, items),
        check_wheels(base, items),
        check_docker(base, items),
        check_installers(items),
        check_gguf_run(base, items, which=gguf_which, runner=gguf_runner),
    ]
    result = {
        "ok": all(check["ok"] for check in checks),
        "archive": base,
        "checked_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "items": len(items),
        "checks": checks,
        "untested": sum(check["untested"] for check in checks),
        "message": closing_line(checks),
        "network": "not used",
    }
    if report_dir:
        atomic_write_json(Path(report_dir) / REPORT_NAME, result)
    return result


def summary_lines(result: dict) -> list[str]:
    lines = []
    for check in result["checks"]:
        lines.append(f"{check['state'].upper():13} {check['name']} ({check['checked']} checked) {check['detail']}".rstrip())
        lines.extend(f"      {problem}" for problem in check["problems"][:20])
    lines.append(closing_line(result["checks"]))
    return lines
