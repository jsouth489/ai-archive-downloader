"""Favorites and named lists of models."""

import json

import pytest

from app.model_lists import MAX_NAME, CollectionError, Collections, clean_ids, export_list, match_import
from app.team import role_for
from tests.conftest import CATALOG

ITEMS = json.loads(CATALOG.read_text(encoding="utf-8"))["items"]
A, B, C = (item["id"] for item in ITEMS[:3])


def test_favorites_and_lists_are_kept_on_disk(tmp_path):
    store = Collections(tmp_path)
    assert store.set_favorite(A, True) == [A]
    store.set_favorite(A, True)
    assert store.favorites() == [A]
    entry = store.create("Laptop kit", [A, B, A])
    assert entry["items"] == [A, B]
    assert entry["id"] == "laptop-kit"
    again = Collections(tmp_path)
    assert again.favorites() == [A]
    assert again.get("laptop-kit")["items"] == [A, B]
    assert again.membership() == {A: ["laptop-kit"], B: ["laptop-kit"]}
    assert again.lists_for(B) == ["laptop-kit"]
    again.set_favorite(A, False)
    assert again.favorites() == []


def test_list_names_ids_and_changes_are_checked(tmp_path):
    store = Collections(tmp_path)
    store.create("Kit", [])
    with pytest.raises(CollectionError) as dup:
        store.create("kit", [])
    assert dup.value.status == 409
    with pytest.raises(CollectionError):
        store.create("   ", [])
    with pytest.raises(CollectionError):
        store.create("x" * (MAX_NAME + 1), [])
    assert len(store.create("x" * MAX_NAME, [])["name"]) == MAX_NAME
    with pytest.raises(CollectionError):
        clean_ids(["../etc/passwd"])
    changed = store.change_items("kit", add=[A, B, C], remove=[])
    assert changed["items"] == [A, B, C]
    assert store.change_items("kit", add=[], remove=[B])["items"] == [A, C]
    assert store.rename("kit", "Travel")["name"] == "Travel"
    store.delete("kit")
    with pytest.raises(CollectionError) as missing:
        store.get("kit")
    assert missing.value.status == 404


def test_a_damaged_file_is_set_aside(tmp_path):
    (tmp_path / "collections.json").write_text("{not json", encoding="utf-8")
    store = Collections(tmp_path)
    assert store.lists() == [] and store.favorites() == []
    assert (tmp_path / "collections.damaged.json").exists()


def test_export_and_import_match_rows_by_id_key_or_source():
    by_id = {item["id"]: item for item in ITEMS}
    payload = export_list({"name": "Kit", "items": [A, B]}, by_id)
    assert payload["format"] == "offline-ai-archive-list"
    assert [row["id"] for row in payload["items"]] == [A, B]
    payload["items"][1] = {"src": by_id[B]["src"], "name": "renamed"}
    payload["items"].append({"id": "nope", "name": "Gone model"})
    name, found, missing = match_import(payload, ITEMS)
    assert name == "Kit"
    assert found[:2] == [A, B]
    assert missing == ["Gone model"]
    with pytest.raises(CollectionError):
        match_import({"format": "something-else"}, ITEMS)


def test_list_routes_star_filter_queue_plan_and_export(client):
    assert client.put(f"/api/favorites/{A}").json()["items"] == [A]
    assert client.put("/api/favorites/not-a-row").status_code == 404
    rows = client.get("/api/items", params={"collection": "favorites"}).json()["items"]
    assert [row["id"] for row in rows] == [A]
    assert rows[0]["favorite"] is True

    made = client.post("/api/lists", json={"name": "Kit", "item_ids": [A, B]}).json()
    assert made["count"] == 2 and made["missing"] == 0
    assert client.post("/api/lists", json={"name": "Bad", "item_ids": ["nope"]}).status_code == 404
    rows = client.get("/api/items", params={"collection": made["id"]}).json()["items"]
    assert {row["id"] for row in rows} == {A, B}
    assert all(made["id"] in row["lists"] for row in rows)

    changed = client.post(f"/api/lists/{made['id']}/items", json={"add": [C], "remove": [A]}).json()
    assert changed["items"] == [B, C]
    assert client.patch(f"/api/lists/{made['id']}", json={"name": "Desk"}).json()["name"] == "Desk"

    exported = client.get(f"/api/lists/{made['id']}/export").json()
    exported["name"] = "Copy"
    imported = client.post("/api/lists/import", json={"payload": exported}).json()
    assert imported["items"] == [B, C] and imported["not_found"] == []

    planned = client.post(f"/api/lists/{made['id']}/plan", json={"drive_gb": 100000}).json()
    assert set(planned["item_ids"]) <= {B, C}
    assert planned["list"]["name"] == "Desk"

    queued = client.post(f"/api/lists/{made['id']}/queue", json={"confirm_space": True}).json()
    assert set(queued["queued"]) <= {B, C}
    assert client.get("/api/lists").json()["lists"][0]["count"] == 2
    assert client.delete(f"/api/lists/{made['id']}").json() == {"ok": True}
    assert client.get(f"/api/lists/{made['id']}").status_code == 404


def test_operators_can_change_lists_and_favorites():
    assert role_for("PUT", "/api/favorites/s01-001") == "operator"
    assert role_for("POST", "/api/lists") == "operator"
    assert role_for("POST", "/api/lists/kit/queue") == "operator"
    assert role_for("DELETE", "/api/lists/kit") == "operator"
    assert role_for("GET", "/api/lists") == "viewer"
