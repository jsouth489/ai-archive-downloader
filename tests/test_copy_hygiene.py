
from app.main import ROOT

BANNED = ("\u2014", "\u2013")
SCAN = [ROOT / "README.md", ROOT / "SECURITY.md", ROOT / "start.bat", ROOT / "start.ps1", ROOT / "static", ROOT / "docs"]


def test_ui_and_docs_have_no_em_dash():
    files = []
    for entry in SCAN:
        if entry.is_dir():
            files.extend(entry.rglob("*"))
        else:
            files.append(entry)
    for path in files:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for mark in BANNED:
            assert mark not in text, path
