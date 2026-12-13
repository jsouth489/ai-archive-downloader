"""Goal-based starter packs for a first launch.

Each pack is a rule (goals, a drive size and the hardware it assumes) that runs the
fit-to-drive planner on the current catalog. Only the full archive takes uncensored rows;
the other packs leave them out unless you add them yourself. Nothing is a fixed list of item ids, so the
packs keep working when the catalog changes.
"""

from __future__ import annotations

from app.planner import plan

STARTER_PACKS = (
    {
        "id": "survival-kit",
        "title": "Survival kit: smallest useful set",
        "blurb": "A small chat model, speech, search models, runtimes and offline reference, sized for a 256 GB drive and an ordinary laptop.",
        "drive_gb": 256,
        "vram_gb": 8,
        "ram_gb": 16,
        "goals": ["suite:1", "suite:5", "suite:6", "suite:9", "suite:10"],
        "tiers": ["core"],
    },
    {
        "id": "chat-coding-gpu",
        "title": "Chat and coding on one GPU",
        "blurb": "Daily-driver and coding models that run on one 24 GB GPU with 64 GB of RAM, plus coding tools and runtimes, on a 1 TB drive.",
        "drive_gb": 1000,
        "vram_gb": 24,
        "ram_gb": 64,
        "goals": ["suite:1", "suite:2", "suite:9"],
    },
    {
        "id": "images-video",
        "title": "Images and video",
        "blurb": "ComfyUI with image and video models and their encoders, sized for a 24 GB GPU and a 1 TB drive.",
        "drive_gb": 1000,
        "vram_gb": 24,
        "ram_gb": 64,
        "goals": ["suite:7", "suite:8"],
    },
    {
        "id": "security-lab",
        "title": "Everything for a security lab",
        "blurb": "Security and coding models, OCR, search models, runtimes and offline reference for an air-gapped lab, on a 4 TB drive.",
        "drive_gb": 4000,
        "vram_gb": 48,
        "ram_gb": 128,
        "goals": ["suite:2", "suite:4", "suite:5", "suite:9", "suite:10"],
    },
    {
        "id": "workstation",
        "title": "Workstation archive",
        "blurb": "One variant of every model a 48 GB GPU with 128 GB of RAM can run, plus every tool, on a 4 TB drive.",
        "drive_gb": 4000,
        "vram_gb": 48,
        "ram_gb": 128,
        "goals": [],
    },
    {
        "id": "full-archive",
        "title": "Full archive",
        "blurb": "Every catalog item and every variant, including frontier weights that need server-class memory. Plan on 24 TB or more.",
        "drive_gb": 24000,
        "vram_gb": None,
        "ram_gb": None,
        "goals": [],
        "one_variant": False,
        "exclude_tags": [],
    },
)


def get_starter_pack(pack_id: str) -> dict | None:
    for pack in STARTER_PACKS:
        if pack["id"] == pack_id:
            return pack
    return None


def plan_starter_pack(pack: dict, items: list[dict], records: dict | None, suites: list[dict] | None = None) -> dict:
    return plan(
        items,
        records or {},
        pack["drive_gb"],
        vram_gb=pack.get("vram_gb"),
        ram_gb=pack.get("ram_gb"),
        goals=pack.get("goals") or [],
        one_variant=pack.get("one_variant", True),
        suites=suites,
        tiers=pack.get("tiers"),
        exclude_tags=pack.get("exclude_tags", ["uncensored"]),
    )


def list_starter_packs(items: list[dict], records: dict | None, suites: list[dict] | None = None) -> list[dict]:
    rows = []
    for pack in STARTER_PACKS:
        result = plan_starter_pack(pack, items, records, suites)
        rows.append({
            "id": pack["id"],
            "title": pack["title"],
            "blurb": pack["blurb"],
            "drive_gb": pack["drive_gb"],
            "vram_gb": pack.get("vram_gb"),
            "ram_gb": pack.get("ram_gb"),
            "goals": list(pack.get("goals") or []),
            "tiers": list(pack.get("tiers") or []),
            "one_variant": pack.get("one_variant", True),
            "exclude_tags": list(pack.get("exclude_tags", ["uncensored"])),
            "total_gb": result["total_gb"],
            "download_gb": result["download_gb"],
            "item_count": len(result["items"]),
            "item_ids": result["item_ids"],
            "fits": result["fits"],
            "summary": result["summary"],
        })
    return rows
