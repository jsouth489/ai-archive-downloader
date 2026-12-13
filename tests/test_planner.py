"""Fit-to-drive planner and first-launch starter packs, against the real catalog."""

import json

import pytest
from fastapi.testclient import TestClient

from app.disk import MutableDisk
from app.main import create_app
from app.planner import item_gb, memory_needed_gb, plan, variant_key
from app.routes import plan as plan_routes
from app.starter_packs import STARTER_PACKS, list_starter_packs
from tests.conftest import AUTH, CATALOG, make_config

DATA = json.loads(CATALOG.read_text(encoding="utf-8"))
ITEMS = DATA["items"]
SUITES = DATA["suites"]
BY_ID = {item["id"]: item for item in ITEMS}


def _client(tmp_path, disk=None):
    app = create_app(make_config(tmp_path, disk=disk or MutableDisk(10**18)))
    if not any(getattr(route, "path", "") == "/api/planner" for route in app.routes):
        plan_routes.register(app)
    return app


def test_sizes_add_up_and_fit_the_budget():
    result = plan(ITEMS, {}, 1000, goals=["suite:1", "suite:2"], suites=SUITES)
    assert result["fits"]
    total = sum(item_gb(BY_ID[i]) for i in result["item_ids"])
    assert result["total_gb"] == pytest.approx(total, abs=0.1)
    assert result["download_gb"] <= result["budget_gb"]
    assert result["budget_gb"] == pytest.approx(1000 - 50)
    assert result["leftover_gb"] == pytest.approx(result["budget_gb"] - result["download_gb"], abs=0.1)
    assert all(row["reason"] for row in result["items"])
    assert all(row["reason"] for row in result["skipped"])
    picked = set(result["item_ids"])
    assert all(row["id"] not in picked for row in result["skipped"])
    assert picked | {row["id"] for row in result["skipped"]} == {i["id"] for i in ITEMS}


def test_goals_filter_by_suite_category_and_section():
    result = plan(ITEMS, {}, 100000, goals=["suite:7"])
    assert result["item_ids"] and all(BY_ID[i]["suite"] == 7 for i in result["item_ids"])
    result = plan(ITEMS, {}, 100000, goals=["knowledge_datasets"])
    assert result["item_ids"] and all(BY_ID[i]["category"] == "knowledge_datasets" for i in result["item_ids"])
    result = plan(ITEMS, {}, 100000, goals=["installers"])
    assert result["item_ids"] and all(BY_ID[i]["section"] == "installers" for i in result["item_ids"])


def test_companion_groups_stay_together():
    result = plan(ITEMS, {}, 100000, goals=["suite:7"], vram_gb=24, ram_gb=64)
    picked = set(result["item_ids"])
    groups = {}
    for item in ITEMS:
        if item.get("companion_group"):
            groups.setdefault(item["companion_group"], set()).add(item["id"])
    for members in groups.values():
        assert members <= picked or not (members & picked)
    assert {"s07-007", "s07-008", "s07-009"} <= picked
    # A tight budget drops the whole group rather than a lone VAE or encoder.
    tight = plan(ITEMS, {}, 9, reserve_pct=0, goals=["suite:7"], include_ids=[], exclude_ids=[])
    assert not ({"s07-008", "s07-009"} & set(tight["item_ids"])) or {"s07-007", "s07-008", "s07-009"} <= set(tight["item_ids"])


def test_hardware_filter_and_memory_estimate():
    assert memory_needed_gb(BY_ID["s01-003"]) == pytest.approx(33.5 * 1.1, abs=0.1)
    assert memory_needed_gb(BY_ID["s01-001"]) == pytest.approx(113.7 * 1.2, abs=0.1)
    result = plan(ITEMS, {}, 100000, vram_gb=8, ram_gb=16, goals=["suite:1"])
    for item_id in result["item_ids"]:
        assert memory_needed_gb(BY_ID[item_id]) <= 24
    skipped = {row["id"]: row["reason"] for row in result["skipped"]}
    assert "memory" in skipped["s01-001"] or "variant" in skipped["s01-001"]
    # Tools and datasets have no hardware limit.
    tools = plan(ITEMS, {}, 100000, vram_gb=1, ram_gb=1, goals=["suite:9", "knowledge_datasets"])
    assert "s09-001" in tools["item_ids"] and "s10-012" in tools["item_ids"]


def test_one_variant_per_model_prefers_what_fits_the_hardware():
    assert variant_key(BY_ID["s01-001"]) == variant_key(BY_ID["s01-003"]) == variant_key(BY_ID["s01-002"])
    assert variant_key(BY_ID["s01-006"]) == variant_key(BY_ID["s01-007"])
    assert variant_key(BY_ID["s01-009"]) != variant_key(BY_ID["s01-010"])
    assert variant_key(BY_ID["s09-001"]) is None
    result = plan(ITEMS, {}, 100000, vram_gb=24, ram_gb=24, goals=["suite:1"])
    picked = set(result["item_ids"])
    qwen = {"s01-001", "s01-002", "s01-003", "s01-004"} & picked
    assert qwen == {"s01-003"}
    reasons = {row["id"]: row["reason"] for row in result["skipped"]}
    assert "s01-001" in reasons
    every = plan(ITEMS, {}, 100000, one_variant=False, goals=["suite:1"])
    assert {"s01-001", "s01-002", "s01-003", "s01-004"} <= set(every["item_ids"])


def test_archived_items_are_free_and_preferred():
    records = {"s01-001": {"status": "completed"}}
    result = plan(ITEMS, records, 1000, goals=["suite:1"], suites=SUITES)
    row = next(r for r in result["items"] if r["id"] == "s01-001")
    assert row["archived"] and row["download_gb"] == 0 and "Already archived" in row["reason"]
    assert "s01-001" not in result["download_ids"]
    # The archived full weights win the variant group, so the GGUF is not downloaded again.
    assert "s01-003" not in result["item_ids"]
    # With no free_gb, archived bytes are taken off the drive.
    assert result["free_gb"] == pytest.approx(1000 - 113.7, abs=0.1)
    assert plan(ITEMS, records, 1000, free_gb=300, goals=["suite:1"])["free_gb"] == 300


def test_include_and_exclude_and_manual():
    result = plan(ITEMS, {}, 10, include_ids=["s01-016", "s07-008"], exclude_ids=["s02-011"], goals=["suite:2"])
    picked = {row["id"]: row for row in result["items"]}
    assert picked["s01-016"]["forced"] and "asked" in picked["s01-016"]["reason"]
    assert {"s07-007", "s07-008", "s07-009"} <= set(picked)
    assert not result["fits"]
    assert "s02-011" not in picked
    skipped = {row["id"]: row["reason"] for row in result["skipped"]}
    assert skipped["s02-011"] == "You left it out."
    assert "by hand" in skipped["s10-001"]
    assert plan(ITEMS, {}, 10, include_ids=["nope"])["unknown_ids"] == ["nope"]


def test_plan_is_deterministic():
    first = plan(ITEMS, {}, 2000, vram_gb=24, ram_gb=64, suites=SUITES)
    second = plan(list(ITEMS), {}, 2000, vram_gb=24, ram_gb=64, suites=SUITES)
    assert first == second


def test_starter_packs_fit_their_drives_and_differ():
    packs = list_starter_packs(ITEMS, {}, SUITES)
    assert len(packs) == len(STARTER_PACKS) >= 4
    for pack in packs:
        assert pack["fits"], pack["id"]
        assert pack["item_count"] > 0
        assert pack["download_gb"] <= pack["drive_gb"]
        assert pack["title"] and pack["blurb"]
    sizes = [pack["drive_gb"] for pack in packs]
    assert min(sizes) <= 256 and max(sizes) >= 10000
    survival = next(p for p in packs if p["id"] == "survival-kit")
    assert any(BY_ID[i]["category"] == "open_weight_model" for i in survival["item_ids"])
    full = next(p for p in packs if p["id"] == "full-archive")
    assert full["item_count"] >= len([i for i in ITEMS if i["method"] != "manual"])


def test_planner_routes_plan_and_queue(tmp_path):
    app = _client(tmp_path)
    with TestClient(app, headers=AUTH) as client:
        response = client.post("/api/planner", json={"drive_gb": 300, "vram_gb": 8, "ram_gb": 16, "goals": ["suite:5"]})
        assert response.status_code == 200
        body = response.json()
        assert body["fits"] and body["item_ids"]
        bad = client.post("/api/planner", json={"drive_gb": 0})
        assert bad.status_code == 422
        queued = client.post("/api/planner/queue", json={"drive_gb": 300, "goals": ["suite:5"]})
        assert queued.status_code == 200
        assert set(queued.json()["result"]["queued"]) == set(queued.json()["plan"]["download_ids"])
        snapshot = app.state.state.snapshot()
        assert all(snapshot["items"][i]["status"] == "queued" for i in queued.json()["result"]["queued"])
        packs = client.get("/api/starter-packs").json()["packs"]
        assert {p["id"] for p in packs} == {p["id"] for p in STARTER_PACKS}
        assert client.post("/api/starter-packs/nope/queue", json={}).status_code == 404


def test_planner_queue_asks_before_running_out_of_space(tmp_path):
    app = _client(tmp_path, disk=MutableDisk(10 * 10**9))
    with TestClient(app, headers=AUTH) as client:
        response = client.post("/api/starter-packs/survival-kit/queue", json={})
        assert response.status_code == 409
        assert "preflight" in response.json()["detail"]
        plan_free = client.post("/api/planner", json={"drive_gb": 1000, "use_free_space": True, "goals": ["suite:5"]}).json()
        assert plan_free["free_gb"] == pytest.approx(10, abs=0.01)
        assert plan_free["download_gb"] <= plan_free["budget_gb"]
        ok = client.post("/api/starter-packs/survival-kit/queue", json={"confirm_space": True})
        assert ok.status_code == 200 and ok.json()["result"]["queued"]


def test_a_measured_gguf_header_beats_the_size_guess():
    item = dict(BY_ID["s01-001"])
    guess = memory_needed_gb(item)
    measured = {"hardware": {"quant": "Q4_K_M", "vram_gb": 12.5, "source": "gguf header"}}
    assert memory_needed_gb(item, measured) == 12.5
    # A quant read from the header picks the factor even without a measured figure.
    quant_only = {"hardware": {"quant": "Q4_K_M", "source": "gguf header"}}
    assert memory_needed_gb(item, quant_only) == round(item_gb(item) * 1.1, 1) < guess
    # An estimate stored earlier is not treated as measured.
    assert memory_needed_gb(item, {"hardware": {"vram_gb": 1.0, "source": "estimate"}}) == guess


def test_the_plan_uses_the_measured_memory():
    item = BY_ID["s01-001"]
    records = {item["id"]: {"hardware": {"quant": "Q4_K_M", "vram_gb": 20.0, "source": "gguf header"}}}
    loose = plan([item], {}, drive_gb=10_000, vram_gb=24, ram_gb=0)
    tight = plan([item], records, drive_gb=10_000, vram_gb=24, ram_gb=0)
    assert loose["item_ids"] == [] and "memory" in str(loose["skipped"]).lower()
    assert tight["item_ids"] == [item["id"]]
