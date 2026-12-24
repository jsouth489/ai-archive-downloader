"""License summary generator: Markdown, JSON, CLI, UI export, and the compliance pack."""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.compliance import PACK_DIR, export_pack
from app.license_summary import license_summary, to_json, to_markdown
from app.main import create_app
from tests.conftest import AUTH, make_config

ITEMS = [
    {"id": "a", "name": "Alpha", "license": "Apache 2.0", "category": "open_weight_model", "method": "hf_snapshot", "src": "org/alpha"},
    {"id": "b", "name": "Beta", "license": "MIT", "category": "open_weight_model", "method": "hf_snapshot", "src": "org/beta"},
    {"id": "c", "name": "Gamma", "license": "Apache-2.0", "category": "tool", "method": "git", "src": "https://github.com/org/gamma"},
    {"id": "d", "name": "Delta", "license": "Unknown", "category": "open_weight_model", "method": "hf_snapshot", "src": "org/delta"},
]


def test_summary_aggregates_spdx_and_kinds():
    records = {row["id"]: {"status": "completed"} for row in ITEMS}
    summary = license_summary(ITEMS, records, scope="archive")
    assert summary["item_count"] == 4
    assert summary["model_count"] == 3
    by_id = {row["spdx"] or row["license"]: row for row in summary["licenses"]}
    apache = by_id.get("Apache-2.0") or by_id.get("Apache 2.0")
    assert apache["count"] == 2
    assert summary["by_kind"]["open"] >= 2
    assert summary["by_kind"]["unknown"] == 1
    markdown = to_markdown(summary)
    assert markdown.startswith("# License summary")
    assert "Apache-2.0" in markdown or "Apache 2.0" in markdown
    assert "not legal advice" in markdown.lower()
    payload = json.loads(to_json(summary))
    assert payload["item_count"] == 4
    assert "\u2014" not in markdown and "\u2013" not in markdown


def test_archive_scope_skips_items_that_are_not_tracked():
    summary = license_summary(ITEMS, {"a": {"status": "completed"}}, scope="archive")
    assert summary["item_count"] == 1
    everything = license_summary(ITEMS, {}, scope="all")
    assert everything["item_count"] == 4


def test_summary_routes_cli_and_compliance_pack(tmp_path, capsys):
    app = create_app(make_config(tmp_path))
    item = next(row for row in app.state.catalog.items.values() if row.get("src") == "Qwen/Qwen4-35B-A3B" and row.get("method") == "hf_snapshot")
    app.state.state.update_record(item["id"], status="completed")
    with TestClient(app, headers=AUTH) as client:
        md = client.get("/api/reports/licenses.md")
        assert md.status_code == 200
        assert "License summary" in md.text
        js = client.get("/api/reports/licenses.json")
        assert js.status_code == 200
        body = js.json()
        assert body["item_count"] >= 1
        assert client.get("/api/reports/licenses.md", params={"scope": "nope"}).status_code == 400
    base = Path(app.state.state.base_dir)
    (base / "ARCHIVE-MANIFEST.json").write_text('{"items": []}', encoding="utf-8")
    pack = export_pack(str(base), app.state.config.data_dir, app.state.catalog.all_items([]), app.state.state.snapshot()["items"])
    assert (base / PACK_DIR / "LICENSE-SUMMARY.md").is_file()
    assert (base / PACK_DIR / "LICENSE-SUMMARY.json").is_file()
    assert "LICENSE-SUMMARY.md" in pack["copied"]
    from app.cli import build_parser, main

    args = build_parser().parse_args(["licenses", "--archive", str(base), "--json"])
    assert args.command == "licenses" and args.json
    # CLI reads the chosen archive from --archive.
    code = main(["--data-dir", str(tmp_path / "cli-data"), "licenses", "--archive", str(base), "--json"])
    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    assert "licenses" in printed
