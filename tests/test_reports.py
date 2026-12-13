"""License report CSV."""

import csv
import io

from fastapi.testclient import TestClient

from app.main import create_app
from app.reports import _cell, license_rows, to_csv
from tests.conftest import AUTH, make_config


def _rows(text):
    return list(csv.DictReader(io.StringIO(text)))


def test_report_lists_only_archive_items_by_default(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk))
    item = next(row for row in app.state.catalog.items.values() if row.get("src") == "Qwen/Qwen4-35B-A3B" and row.get("method") == "hf_snapshot")
    with TestClient(app, headers=AUTH) as client:
        empty = client.get("/api/reports/licenses.csv")
        assert empty.status_code == 200
        assert empty.headers["content-type"].startswith("text/csv")
        assert "archive-licenses.csv" in empty.headers["content-disposition"]
        assert _rows(empty.text) == []
        app.state.state.update_record(item["id"], status="completed")
        rows = _rows(client.get("/api/reports/licenses.csv").text)
        assert [row["id"] for row in rows] == [item["id"]]
        assert rows[0]["license"] == "Apache 2.0"
        assert rows[0]["license_kind"] == "open"
        assert rows[0]["page_url"] == "https://huggingface.co/Qwen/Qwen4-35B-A3B"
        everything = _rows(client.get("/api/reports/licenses.csv", params={"scope": "all"}).text)
        assert len(everything) == 289
        assert {row["license_kind"] for row in everything} <= {"open", "restricted", "custom", "unknown"}
        assert client.get("/api/reports/licenses.csv", params={"scope": "nope"}).status_code == 400


def test_report_needs_the_token(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk))
    with TestClient(app) as client:
        assert client.get("/api/reports/licenses.csv").status_code in {401, 403}


def test_cells_cannot_start_a_spreadsheet_formula():
    assert _cell("=HYPERLINK(1)") == "'=HYPERLINK(1)"
    assert _cell("@SUM") == "'@SUM"
    assert _cell("Apache 2.0") == "Apache 2.0"
    item = {"id": "x", "name": "=cmd|' /C calc'!A0", "license": "MIT", "src": "+evil", "kind": "web", "method": "http"}
    text = to_csv(license_rows([item], {}, "all"))
    row = _rows(text)[0]
    assert row["name"].startswith("'=")
    assert row["source"].startswith("'+")
