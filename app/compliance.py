"""One-action compliance pack: manifest, AI-BOM, attestations, licenses, drill results."""

from __future__ import annotations

import shutil
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from app.aibom import BOM_NAME
from app.attest import ATTEST_DIR
from app.license_summary import license_summary, to_json, to_markdown
from app.manifest import MANIFEST_NAME
from app.paths import join_path
from app.reports import license_rows, to_csv
from app.signing import ARCHIVE_PUB, SIG_NAME
from app.smoke import REPORT_NAME
from app.util import atomic_write_json

PACK_DIR = "COMPLIANCE-PACK"
PACK_ZIP = "COMPLIANCE-PACK.zip"
README_NAME = "README.txt"


class ComplianceError(Exception):
    pass


def _copy_if(src: Path, dest: Path) -> bool:
    if not src.is_file():
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    return True


def export_pack(base_dir: str, data_dir: str | Path, items: list[dict], records: dict, *, make_zip: bool = True) -> dict:
    base = Path(base_dir)
    if not base.is_dir():
        raise ComplianceError("The archive folder is not reachable.")
    stamp = datetime.now(UTC).replace(microsecond=0).isoformat()
    folder = Path(join_path(base_dir, PACK_DIR))
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    copied = []
    missing = []
    for name in (MANIFEST_NAME, SIG_NAME, ARCHIVE_PUB, "SHA256SUMS", BOM_NAME, f"{BOM_NAME}.sig", REPORT_NAME):
        src = base / name if name != REPORT_NAME else Path(data_dir) / REPORT_NAME
        if name == REPORT_NAME and not src.is_file():
            src = base / REPORT_NAME
        if _copy_if(src, folder / Path(name).name):
            copied.append(Path(name).name)
        else:
            missing.append(Path(name).name)
    attest_src = base / ATTEST_DIR
    if attest_src.is_dir():
        shutil.copytree(attest_src, folder / ATTEST_DIR)
        copied.append(ATTEST_DIR)
    else:
        missing.append(ATTEST_DIR)
    license_csv = to_csv(license_rows(items, records, "archive"))
    (folder / "LICENSES.csv").write_text(license_csv, encoding="utf-8", newline="")
    copied.append("LICENSES.csv")
    summary = license_summary(items, records, "archive")
    (folder / "LICENSE-SUMMARY.md").write_text(to_markdown(summary), encoding="utf-8")
    (folder / "LICENSE-SUMMARY.json").write_text(to_json(summary), encoding="utf-8")
    copied.extend(["LICENSE-SUMMARY.md", "LICENSE-SUMMARY.json"])
    drill = Path(data_dir) / "drill-report.json"
    if drill.is_file():
        shutil.copy2(drill, folder / "drill-report.json")
        copied.append("drill-report.json")
    readme = (
        "Compliance pack for this offline AI archive.\n"
        f"Written {stamp}.\n"
        "It holds the signed manifest, the AI bill of materials, attestations, the license report,\n"
        "and the latest smoke or drill report when one has been saved.\n"
        "Check signatures with the public key ARCHIVE-MANIFEST.pub.\n"
    )
    (folder / README_NAME).write_text(readme, encoding="utf-8")
    copied.append(README_NAME)
    zip_path = None
    if make_zip:
        zip_path = Path(join_path(base_dir, PACK_ZIP))
        if zip_path.exists():
            zip_path.unlink()
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(folder.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(folder).as_posix())
    summary = {
        "ok": MANIFEST_NAME in copied,
        "folder": str(folder),
        "zip": str(zip_path) if zip_path else "",
        "copied": copied,
        "missing": missing,
        "written_at": stamp,
        "message": (
            "Compliance pack written."
            if MANIFEST_NAME in copied
            else "The pack was written, but the archive manifest is missing. Export the manifest first."
        ),
    }
    atomic_write_json(Path(data_dir) / "compliance-pack.json", summary)
    return summary
