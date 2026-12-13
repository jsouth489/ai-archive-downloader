"""Feature: your own note and tags on any row, kept out of catalog.json."""

import hashlib

from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import AUTH, CATALOG, make_config

ITEM_ID = "s02-012"


def _client(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk))
    return app, TestClient(app, headers=AUTH)


def test_note_and_tags_show_on_the_row_and_in_search(tmp_path, clock, disk):
    before = hashlib.sha256(CATALOG.read_bytes()).hexdigest()
    _, client = _client(tmp_path, clock, disk)
    saved = client.patch(f"/api/items/{ITEM_ID}/meta", json={"note": "Used on the red team laptop", "tags": ["Field Kit", "field kit", "offline"]}).json()
    assert saved["user_tags"] == ["field kit", "offline"] and saved["user_note"] == "Used on the red team laptop"
    rows = client.get("/api/items", params={"tag": "field kit"}).json()["items"]
    assert [row["id"] for row in rows] == [ITEM_ID] and rows[0]["user_note"] == "Used on the red team laptop"
    assert [row["id"] for row in client.get("/api/items", params={"q": "red team laptop"}).json()["items"]] == [ITEM_ID]
    assert hashlib.sha256(CATALOG.read_bytes()).hexdigest() == before


def test_note_survives_export_and_import(tmp_path, clock, disk):
    _, client = _client(tmp_path, clock, disk)
    client.patch(f"/api/items/{ITEM_ID}/meta", json={"note": "Keep v2.5.1", "tags": ["pinned-by-hand"]})
    exported = client.get("/api/export").json()
    fresh_dir = tmp_path / "other"
    fresh_dir.mkdir()
    _, other = _client(fresh_dir, clock, disk)
    assert other.post("/api/import", json=exported).status_code == 200
    row = next(row for row in other.get("/api/items").json()["items"] if row["id"] == ITEM_ID)
    assert row["user_note"] == "Keep v2.5.1" and row["user_tags"] == ["pinned-by-hand"]


def test_bad_input_and_unknown_ids_are_refused(tmp_path, clock, disk):
    _, client = _client(tmp_path, clock, disk)
    assert client.patch("/api/items/no-such-row/meta", json={"note": "x"}).status_code == 404
    assert client.patch(f"/api/items/{ITEM_ID}/meta", json={"tags": ["x" * 41]}).status_code == 400
    assert client.patch(f"/api/items/{ITEM_ID}/meta", json={"tags": [f"t{n}" for n in range(21)]}).status_code == 400
    assert client.patch(f"/api/items/{ITEM_ID}/meta", json={"note": "a\x07b"}).status_code == 400
    cleared = client.patch(f"/api/items/{ITEM_ID}/meta", json={"note": "", "tags": []}).json()
    assert cleared == {"id": ITEM_ID, "user_note": "", "user_tags": []}
