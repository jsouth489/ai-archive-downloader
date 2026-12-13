"""Offline full-text search over the catalog and archived model cards."""

import os

from fastapi.testclient import TestClient

from app.main import create_app
from app.mcp_server import ArchiveReader, handle
from app.routes import search as search_routes
from app.search_index import MAX_FILE_BYTES, SearchIndex, fts_query, search_readonly
from tests.conftest import AUTH, CATALOG, make_config

ITEMS = [
    {"id": "a", "name": "Alpha Coder", "maker": "Acme", "license": "Apache 2.0", "note": "Writes code.", "relpath": "01/alpha"},
    {"id": "b", "name": "Beta Vision", "maker": "Bmaker", "license": "MIT", "note": "Looks at pictures.", "relpath": "02/beta"},
    {"id": "c", "name": "Gamma", "maker": "Cmaker", "license": "MIT", "note": "", "relpath": ""},
]


def _archive(tmp_path):
    base = tmp_path / "archive"
    (base / "01" / "alpha").mkdir(parents=True)
    (base / "01" / "alpha" / "README.md").write_text("# Alpha\nA quantized transformer tuned for Rust and Zig programming.\n")
    (base / "01" / "alpha" / ".git").mkdir()
    (base / "01" / "alpha" / ".git" / "notes.md").write_text("zebrafish should not be indexed")
    (base / "02" / "beta" / "docs").mkdir(parents=True)
    (base / "02" / "beta" / "docs" / "usage.md").write_text("Supports OCR of receipts and charts.")
    return base


def test_query_quoting_is_safe():
    assert fts_query("") == ""
    assert fts_query("  ...  ") == ""
    assert fts_query('rust "zig') == '"rust" "zig"*'
    assert fts_query("NEAR(a b) OR c*") == '"NEAR" "a" "b" "OR" "c"*'
    assert fts_query("x " * 50).count('"x"') == 12


def test_build_and_search(tmp_path):
    base = _archive(tmp_path)
    index = SearchIndex(tmp_path / "data")
    assert index.search("rust")["message"] == "The search index is not built yet."
    status = index.build(ITEMS, {}, str(base))
    assert status["built"] and status["catalog_rows"] == 3 and status["card_files"] == 2
    hits = index.search("rust zig")["results"]
    assert [hit["item_id"] for hit in hits] == ["a"] and hits[0]["source"] == "file" and "[Rust]" in hits[0]["snippet"]
    assert index.search("receipt")["results"][0]["item_id"] == "b"  # the last word matches as a prefix
    assert index.search("zebrafish")["results"] == []
    catalog_hit = index.search("pictures")["results"][0]
    assert catalog_hit["item_id"] == "b" and catalog_hit["source"] == "catalog"
    for odd in ('"', "AND", "NOT OR", "a*b", "(((", "col:value", "🙂", "' OR 1=1 --"):
        reply = index.search(odd)
        assert isinstance(reply["results"], list)


def test_rebuild_is_incremental_and_drops_removed_files(tmp_path):
    base = _archive(tmp_path)
    index = SearchIndex(tmp_path / "data")
    index.build(ITEMS, {}, str(base))
    again = index.build(ITEMS, {}, str(base))
    assert again["last_run"]["files_read"] == 0 and again["last_run"]["files_skipped"] == 2
    readme = base / "01" / "alpha" / "README.md"
    readme.write_text("Now about Haskell.")
    stamp = readme.stat().st_mtime + 5
    os.utime(readme, (stamp, stamp))
    assert index.build(ITEMS, {}, str(base))["last_run"]["files_read"] == 1
    assert index.search("haskell")["results"] and not index.search("rust")["results"]
    (base / "02" / "beta" / "docs" / "usage.md").unlink()
    assert index.build(ITEMS, {}, str(base))["card_files"] == 1
    assert not index.search("receipts")["results"]


def test_big_files_are_capped(tmp_path):
    base = tmp_path / "archive"
    (base / "01" / "alpha").mkdir(parents=True)
    (base / "01" / "alpha" / "README.md").write_text("start " + "filler " * (MAX_FILE_BYTES // 7 + 10) + "tailword")
    index = SearchIndex(tmp_path / "data")
    index.build(ITEMS[:1], {}, str(base))
    assert index.search("start")["results"] and not index.search("tailword")["results"]


def test_routes(tmp_path):
    app = create_app(make_config(tmp_path))
    app.state.search = SearchIndex(tmp_path / "data")
    search_routes.register(app)
    with TestClient(app, headers=AUTH) as client:
        assert client.get("/api/search/status").json()["built"] is False
        built = client.post("/api/search/rebuild").json()
        assert built["catalog_rows"] > 100
        found = client.get("/api/search", params={"q": "qwen"}).json()
        assert found["results"] and found["results"][0]["source"] == "catalog"
        assert client.get("/api/search", params={"q": ""}).json()["results"] == []


def test_mcp_tool_appears_once_the_index_exists(tmp_path):
    data = tmp_path / "data"
    reader = ArchiveReader(str(tmp_path / "archive"), CATALOG, data)

    def tools():
        return [tool["name"] for tool in handle(reader, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]]

    assert "search_model_cards" not in tools()
    SearchIndex(data).build(ITEMS, {}, str(_archive(tmp_path)))
    assert "search_model_cards" in tools()
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "search_model_cards", "arguments": {"query": "zig"}}}
    result = handle(reader, call)["result"]
    assert not result["isError"] and result["structuredContent"]["results"][0]["item_id"] == "a"
    assert search_readonly(data, "nothing-here-at-all")["results"] == []
