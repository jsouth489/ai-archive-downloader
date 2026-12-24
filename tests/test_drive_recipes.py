"""Preloaded drive recipes for Plan a drive and the CLI."""

import json

from fastapi.testclient import TestClient

from app.drive_recipes import DRIVE_RECIPES, get_recipe, list_recipes, plan_recipe
from app.main import ROOT, create_app
from app.planner import is_model
from tests.conftest import AUTH, make_config


def _catalog_items():
    data = json.loads((ROOT / "data" / "catalog.json").read_text(encoding="utf-8"))
    return data["items"], data.get("suites") or []


def test_three_curated_recipes_exist():
    ids = [row["id"] for row in DRIVE_RECIPES]
    assert ids == ["essentials-256", "balanced-1tb", "workstation-4tb"]
    titles = [row["title"] for row in DRIVE_RECIPES]
    assert any("256" in title and "Essential" in title for title in titles)
    assert any("1 TB" in title and "Balanced" in title for title in titles)
    assert any("4 TB" in title for title in titles)
    for row in DRIVE_RECIPES:
        assert row["drive_gb"] in {256, 1000, 4000}
        assert "\u2014" not in row["title"] and "\u2013" not in row["blurb"]


def test_recipe_plan_reports_size_model_count_and_hardware_fit():
    items, suites = _catalog_items()
    recipe = get_recipe("essentials-256")
    result = plan_recipe(recipe, items, {}, suites)
    assert result["recipe_id"] == "essentials-256"
    assert result["drive_gb"] == 256
    assert result["total_gb"] > 0
    assert result["model_count"] == sum(1 for row in result["items"] if is_model(next(i for i in items if i["id"] == row["id"])))
    assert result["model_count"] >= 1
    assert result["hardware_fit"] in {"comfortable", "tight", "too large", "unknown"}
    assert result["item_count"] == len(result["items"])
    listed = {row["id"]: row for row in list_recipes(items, {}, suites)}
    assert listed["balanced-1tb"]["drive_gb"] == 1000
    assert listed["workstation-4tb"]["total_gb"] >= listed["essentials-256"]["total_gb"]


def test_unknown_recipe_is_missing():
    assert get_recipe("no-such") is None


def test_recipe_routes_and_cli(tmp_path, capsys):
    app = create_app(make_config(tmp_path))
    with TestClient(app, headers=AUTH) as client:
        listed = client.get("/api/drive-recipes").json()["recipes"]
        assert [row["id"] for row in listed] == ["essentials-256", "balanced-1tb", "workstation-4tb"]
        planned = client.post("/api/drive-recipes/essentials-256/plan")
        assert planned.status_code == 200
        body = planned.json()
        assert body["recipe_id"] == "essentials-256"
        assert body["model_count"] >= 1
        assert "hardware_fit" in body
        assert client.post("/api/drive-recipes/missing/plan").status_code == 404
    from app.cli import build_parser, main

    args = build_parser().parse_args(["recipe", "list"])
    assert args.command == "recipe" and args.recipe_command == "list"
    assert main(["recipe", "list"]) == 0
    out = capsys.readouterr().out
    assert "essentials-256" in out and "256" in out
    assert main(["recipe", "plan", "balanced-1tb", "--json"]) == 0
    planned = json.loads(capsys.readouterr().out)
    assert planned["recipe_id"] == "balanced-1tb"
    assert planned["model_count"] >= 1
