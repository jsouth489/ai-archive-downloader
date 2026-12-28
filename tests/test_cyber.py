"""Suite 12: cyber security models, and the cyber-security tag across suites."""

import json

from tests.conftest import CATALOG, ROOT

DATA = json.loads(CATALOG.read_text(encoding="utf-8"))
ITEMS = DATA["items"]
SOURCES = json.loads((ROOT / "tools" / "cyber_sources.json").read_text(encoding="utf-8"))
SUITE = [item for item in ITEMS if item["suite"] == 12]


def test_cyber_suite_rows_are_tagged_licensed_and_warned():
    assert len(SUITE) == len(SOURCES["models"]) == 15
    assert any(row["n"] == 12 and row["dir"] == "12-cyber-security" for row in DATA["suites"])
    assert DATA["warnings"]["12"]
    for item in SUITE:
        assert "cyber-security" in item["tags"], item["name"]
        assert item["license"] and item["license"].lower() not in {"other", "unknown"}, item["name"]
        assert not item["gated"], item["name"]
        assert item["relpath"].startswith("12-cyber-security/")
        assert item["maker"] != "Other" and item["model_family"] != "Other", item["name"]
    paths = [item["relpath"] for item in ITEMS if item.get("relpath")]
    assert len(set(paths)) == len(paths)


def test_uncensored_bases_carry_both_tags():
    flagged = {spec["repo"] for spec in SOURCES["models"] if spec.get("uncensored")}
    for item in SUITE:
        assert ("uncensored" in item["tags"]) == (item["src"] in flagged), item["name"]


def test_existing_security_rows_get_the_tag():
    by_id = {item["id"]: item for item in ITEMS}
    for item_id in SOURCES["tag_existing"]:
        assert "cyber-security" in by_id[item_id]["tags"], item_id


def test_gguf_rows_pull_one_quant_and_sizes_match_sources():
    by_repo = {spec["repo"]: spec for spec in SOURCES["models"]}
    for item in SUITE:
        spec = by_repo[item["src"]]
        assert item["size_bytes_est"] == spec["bytes"]
        if "GGUF" in item["name"]:
            assert item["method"] == "hf_files"
            assert sum(name.endswith(".gguf") and "mmproj" not in name for name in item["include"]) == 1, item["name"]


def test_collection_filter_shows_every_cyber_row(client):
    rows = client.get("/api/items", params={"collection": "tag:cyber-security"}).json()["items"]
    want = {item["id"] for item in ITEMS if "cyber-security" in item["tags"]}
    assert {row["id"] for row in rows} == want
    assert len(want) == 21


def test_rebuild_is_stable():
    from tools.add_cyber_suite import apply
    from tools.refresh_catalog import sort_catalog_items

    again = apply(json.loads(CATALOG.read_text(encoding="utf-8")), SOURCES)
    sort_catalog_items(again)
    assert again["items"] == ITEMS
    assert again["packs"] == DATA["packs"]


def test_artex_ultra_is_a_git_source_row_in_its_own_pack():
    row = next(item for item in SUITE if item["src"] == "markmini1234/ARTEX-Ultra")
    assert (row["kind"], row["method"], row["license"]) == ("gh", "git", "AGPL-3.0")
    assert row["relpath"] == "12-cyber-security/ARTEX-Ultra"
    assert row["maker"] == "ARTEX" and row["estimated"]
    packs = [pack for pack in DATA["packs"] if row["id"] in pack["item_ids"]]
    assert [pack["title"] for pack in packs] == ["Cyber security tools"]
