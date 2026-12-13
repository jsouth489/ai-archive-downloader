import json

from app.catalog import filter_items
from app.categories import is_uncensored, matches_uncensored
from app.planner import plan
from app.starter_packs import list_starter_packs
from tests.conftest import CATALOG

DATA = json.loads(CATALOG.read_text(encoding="utf-8"))
ITEMS = DATA["items"]
SUITES = DATA["suites"]
TAGGED = [item for item in ITEMS if is_uncensored(item)]


def test_uncensored_suite_is_tagged_and_warned():
    suite = [item for item in ITEMS if item["suite"] == 11]
    assert len(suite) == 102
    assert all(is_uncensored(item) for item in suite)
    cyber = {item["id"] for item in ITEMS if item["suite"] == 12}
    assert {item["id"] for item in TAGGED} - {item["id"] for item in suite} - cyber == {
        next(i["id"] for i in ITEMS if i["name"] == "Qwen4-35B-A3B abliterated Q4_K_M (community)")
    }
    assert DATA["warnings"]["11"]
    assert any(row["n"] == 11 for row in SUITES)
    obliteratus = [item for item in suite if item["src"].startswith("OBLITERATUS/")]
    assert len({item["src"] for item in obliteratus}) == 29
    assert any(item["src"] == "elder-plinius/OBLITERATUS" for item in suite)
    paths = [item["relpath"] for item in ITEMS if item.get("relpath")]
    assert len(set(paths)) == len(paths)


def test_filter_shows_only_or_hides_uncensored_rows():
    assert matches_uncensored({"tags": ["uncensored"]}, "only")
    assert not matches_uncensored({"tags": []}, "only")
    assert matches_uncensored({}, "hide")
    assert matches_uncensored({"tags": ["uncensored"]}, "all")
    only = filter_items(ITEMS, {}, uncensored="only")
    hidden = filter_items(ITEMS, {}, uncensored="hide")
    assert len(only) == len(TAGGED)
    assert len(only) + len(hidden) == len(ITEMS)
    assert all(is_uncensored(item) for item in only)
    assert not any(is_uncensored(item) for item in hidden)


def test_api_items_reports_tags_and_filters(client):
    rows = client.get("/api/items", params={"uncensored": "only"}).json()["items"]
    assert len(rows) == len(TAGGED)
    assert all(row["uncensored"] and "uncensored" in row["tags"] for row in rows)
    rest = client.get("/api/items", params={"uncensored": "hide"}).json()["items"]
    assert len(rest) == len(ITEMS) - len(TAGGED)
    assert not any(row["uncensored"] for row in rest)


def test_planner_leaves_uncensored_out_unless_asked():
    skipped = plan(ITEMS, {}, 30000, goals=["suite:11"], suites=SUITES, exclude_tags=["uncensored"])
    assert not any(is_uncensored(next(i for i in ITEMS if i["id"] == pid)) for pid in skipped["item_ids"])
    wanted = plan(ITEMS, {}, 30000, goals=["suite:11"], suites=SUITES)
    assert any(is_uncensored(next(i for i in ITEMS if i["id"] == pid)) for pid in wanted["item_ids"])


def test_only_the_full_archive_pack_takes_uncensored_rows():
    by_id = {item["id"]: item for item in ITEMS}
    for pack in list_starter_packs(ITEMS, {}, SUITES):
        has = any(is_uncensored(by_id[i]) for i in pack["item_ids"])
        if pack["id"] == "full-archive":
            assert has
        else:
            assert not has, pack["id"]
