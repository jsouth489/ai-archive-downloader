"""Repeatable air-gap drill: smoke --offline with a real GGUF load, then save the output.

The drill opens no network connection. It writes drill-report.json and a short
checklist next to the smoke report so a NAS or offline drive can be checked the same
way every time.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from app.smoke import run_smoke, summary_lines
from app.util import atomic_write_json

REPORT_NAME = "drill-report.json"
CHECKLIST_NAME = "drill-checklist.txt"

CHECKLIST = (
    "Air-gap drill checklist",
    "1. Copy or mount the archive on the offline computer or NAS share.",
    "2. Disconnect the network, or leave the NAS share as the only disk.",
    "3. Run: offline-ai-archive drill --archive PATH --offline",
    "4. Confirm every smoke check is PASS. NOT TESTED or PARTLY TESTED on gguf_run means models were not loaded:",
    "   install llama.cpp or Ollama there, or load those models by hand, before you rely on them.",
    "5. Run: offline-ai-archive verify PATH",
    "6. Keep drill-report.json with the archive.",
)


def run_drill(archive: str, report_dir: str | Path | None = None, *, gguf_which=None, gguf_runner=None) -> dict:
    smoke = run_smoke(archive, report_dir, gguf_which=gguf_which, gguf_runner=gguf_runner)
    result = {
        "ok": bool(smoke.get("ok")),
        "untested": int(smoke.get("untested") or 0),
        "archive": archive,
        "offline": True,
        "checked_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "smoke": smoke,
        "checklist": list(CHECKLIST),
        "summary": summary_lines(smoke),
        "network": "not used",
    }
    if report_dir:
        folder = Path(report_dir)
        folder.mkdir(parents=True, exist_ok=True)
        atomic_write_json(folder / REPORT_NAME, result)
        (folder / CHECKLIST_NAME).write_text("\n".join(CHECKLIST) + "\n", encoding="utf-8")
        result["report"] = str(folder / REPORT_NAME)
        result["checklist_path"] = str(folder / CHECKLIST_NAME)
    return result
