"""Curated drive recipes for Plan a drive.

Each recipe is a drive size plus the hardware it assumes. Planning runs the fit-to-drive
planner on the current catalog, then reports total size, model count and hardware fit.
"""

from __future__ import annotations

from app.fit_advisor import advise_plan
from app.planner import is_model, plan

DRIVE_RECIPES = (
    {
        "id": "essentials-256",
        "title": "256 GB Essentials",
        "blurb": "A small useful archive for a 256 GB drive and an ordinary laptop: chat, speech, search, runtimes and offline reference.",
        "drive_gb": 256,
        "vram_gb": 8,
        "ram_gb": 16,
        "goals": ["suite:1", "suite:5", "suite:6", "suite:9", "suite:10"],
        "tiers": ["core"],
        "one_variant": True,
        "exclude_tags": ["uncensored"],
    },
    {
        "id": "balanced-1tb",
        "title": "1 TB Balanced",
        "blurb": "Daily chat and coding models, tools and runtimes for one 24 GB GPU and a 1 TB drive.",
        "drive_gb": 1000,
        "vram_gb": 24,
        "ram_gb": 64,
        "goals": ["suite:1", "suite:2", "suite:9"],
        "tiers": ["core", "crown"],
        "one_variant": True,
        "exclude_tags": ["uncensored"],
    },
    {
        "id": "workstation-4tb",
        "title": "4 TB Workstation/NAS",
        "blurb": "One variant of every model a 48 GB GPU with 128 GB of RAM can run, plus tools, sized for a 4 TB workstation disk or NAS share.",
        "drive_gb": 4000,
        "vram_gb": 48,
        "ram_gb": 128,
        "goals": [],
        "tiers": ["core", "crown", "opt"],
        "one_variant": True,
        "exclude_tags": ["uncensored"],
    },
)

FIT_RANK = {"too large": 3, "tight": 2, "unknown": 1, "comfortable": 0}


def get_recipe(recipe_id: str) -> dict | None:
    for recipe in DRIVE_RECIPES:
        if recipe["id"] == recipe_id:
            return dict(recipe)
    return None


def _hardware_fit(items: list[dict], records: dict, ram_gb, vram_gb, free_gb) -> str:
    if not items:
        return "unknown"
    rows = advise_plan(items, records, ram_gb, vram_gb, free_gb)
    labels = [row.get("fit") or "unknown" for row in rows]
    if not labels:
        return "unknown"
    return max(labels, key=lambda label: FIT_RANK.get(label, 1))


def plan_recipe(recipe: dict, items: list[dict], records: dict, suites: list[dict] | None = None) -> dict:
    records = records or {}
    result = plan(
        items,
        records,
        recipe["drive_gb"],
        vram_gb=recipe.get("vram_gb"),
        ram_gb=recipe.get("ram_gb"),
        goals=recipe.get("goals") or [],
        exclude_tags=recipe.get("exclude_tags") or [],
        one_variant=recipe.get("one_variant", True),
        suites=suites,
        tiers=recipe.get("tiers"),
    )
    by_id = {item["id"]: item for item in items}
    picked = [by_id[row["id"]] for row in result["items"] if row["id"] in by_id]
    model_count = sum(1 for item in picked if is_model(item))
    fit = _hardware_fit(picked, records, recipe.get("ram_gb"), recipe.get("vram_gb"), result.get("free_gb"))
    summary = (
        f"{recipe['title']}: {len(picked)} items, {model_count} models, "
        f"{result['total_gb']:g} GB on a {recipe['drive_gb']:g} GB drive. Hardware fit: {fit}."
    )
    return {
        **result,
        "recipe_id": recipe["id"],
        "title": recipe["title"],
        "blurb": recipe.get("blurb") or "",
        "item_count": len(picked),
        "model_count": model_count,
        "hardware_fit": fit,
        "vram_gb": recipe.get("vram_gb"),
        "ram_gb": recipe.get("ram_gb"),
        "summary": summary,
    }


def list_recipes(items: list[dict], records: dict, suites: list[dict] | None = None) -> list[dict]:
    rows = []
    for recipe in DRIVE_RECIPES:
        planned = plan_recipe(recipe, items, records, suites)
        rows.append({
            "id": recipe["id"],
            "title": recipe["title"],
            "blurb": recipe["blurb"],
            "drive_gb": recipe["drive_gb"],
            "vram_gb": recipe.get("vram_gb"),
            "ram_gb": recipe.get("ram_gb"),
            "total_gb": planned["total_gb"],
            "download_gb": planned["download_gb"],
            "item_count": planned["item_count"],
            "model_count": planned["model_count"],
            "hardware_fit": planned["hardware_fit"],
            "fits": planned["fits"],
            "summary": planned["summary"],
            "goals": list(recipe.get("goals") or []),
            "tiers": list(recipe.get("tiers") or ["core"]),
            "one_variant": recipe.get("one_variant", True),
            "exclude_tags": list(recipe.get("exclude_tags") or []),
        })
    return rows
