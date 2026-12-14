"""Fit-to-drive planner: pick the catalog items that fit a drive and the computer that will run them.

The plan is deterministic and explains itself. Every pick has a plain reason and every
item left out has one too.

How space is counted
    drive_gb is the size of the drive the archive lives on. free_gb is the space free on it
    now; when it is not given, the planner assumes everything already archived is on that
    drive and the rest is free. A reserve (reserve_pct of the drive, 5 percent by default)
    is kept back. Items already archived cost nothing, because nothing downloads.

How hardware is counted
    When vram_gb or ram_gb is given, each model needs about its file size times 1.1
    (GGUF and other quantized files) or 1.2 (full weights) of memory, against VRAM plus RAM.
    Companion files that load together (a diffusion model, its text encoder and its VAE) are
    counted together. Tools, installers, datasets and documents have no hardware limit.

Variants
    Rows that are the same model in another size or format (BF16, FP8, Q4_K_M GGUF, AWQ,
    a "canonical repo" copy and so on) form one variant group. By default the planner keeps
    one variant per group: the highest tier that fits the hardware and the space left, and
    among equal tiers the smaller download. Set one_variant=False to keep every variant
    that fits.
"""

from __future__ import annotations

import re

DONE_STATUSES = frozenset({"completed", "on_nas"})
MODEL_CATEGORIES = frozenset({"open_weight_model", "encoders_vaes"})
TIER_RANK = {"core": 0, "crown": 1, "opt": 2}
TIER_LABEL = {"core": "Core", "crown": "Crown", "opt": "Optional"}
QUANT_FACTOR = 1.1
FULL_FACTOR = 1.2

_QUANT_WORDS = (
    r"gguf",
    r"ggml",
    r"q[2-8]_[a-z0-9_]+",
    r"iq[1-4]_[a-z0-9_]+",
    r"ud-q[0-9]_[a-z0-9_]+",
    r"awq",
    r"gptq",
    r"exl2",
    r"mlx",
    r"nvfp4",
    r"fp4",
    r"fp8",
    r"int4",
    r"int8",
)
# Full-precision formats name a variant but are not quantized.
_FULL_WORDS = (r"fp16", r"bf16", r"fp32")
QUANT_RE = re.compile(r"\b(" + "|".join(_QUANT_WORDS) + r")\b", re.IGNORECASE)
# Words that describe a copy or a packaging of a model rather than a different model.
_VARIANT_NOISE = re.compile(
    r"\b(" + "|".join(_QUANT_WORDS + _FULL_WORDS) + r"|safetensors|weights|instruct|abliterated|community|canonical repo|canonical|"
    r"diffusion model|\+ vision projector|vision projector)\b",
    re.IGNORECASE,
)


def item_gb(item: dict) -> float:
    gb = item.get("gb")
    if isinstance(gb, (int, float)) and gb >= 0:
        return float(gb)
    est = item.get("size_bytes_est")
    if isinstance(est, (int, float)) and est > 0:
        return float(est) / 1e9
    return 0.0


def is_model(item: dict) -> bool:
    return (item.get("category") or "") in MODEL_CATEGORIES


def is_quantized(item: dict) -> bool:
    text = " ".join(str(item.get(key) or "") for key in ("name", "src")) + " " + " ".join(item.get("include") or [])
    return bool(QUANT_RE.search(text))


# Where a stored hardware block came from. A GGUF header or the Hugging Face model card is
# read from the files themselves, so it beats a guess from the catalog row's name.
MEASURED_SOURCES = frozenset({"gguf header", "huggingface"})
FULL_QUANTS = frozenset({"", "BF16", "FP16", "F16", "FP32", "F32"})


def _stored_hardware(item: dict, record: dict | None) -> dict:
    for stored in ((record or {}).get("hardware"), item.get("hardware")):
        if isinstance(stored, dict) and (stored.get("vram_gb") or stored.get("quant")):
            return stored
    return {}


def memory_needed_gb(item: dict, record: dict | None = None) -> float:
    """Memory to run a model: the measured figure when the files were read, else size times a factor."""
    stored = _stored_hardware(item, record)
    if stored.get("source") in MEASURED_SOURCES and stored.get("vram_gb"):
        try:
            return round(float(stored["vram_gb"]), 1)
        except (TypeError, ValueError):
            pass
    quant = str(stored.get("quant") or "").upper()
    if quant:
        factor = FULL_FACTOR if quant in FULL_QUANTS else QUANT_FACTOR
    else:
        factor = QUANT_FACTOR if is_quantized(item) else FULL_FACTOR
    return round(item_gb(item) * factor, 1)


def variant_key(item: dict) -> str | None:
    """A key shared by rows that are the same model in another size or format, or None."""
    if (item.get("category") or "") != "open_weight_model":
        return None
    name = re.sub(r"\(([^)]*)\)", lambda m: " " + m.group(1) + " ", item.get("name") or "")
    name = _VARIANT_NOISE.sub(" ", name)
    name = re.sub(r"[^a-z0-9.]+", " ", name.lower()).strip()
    if not name:
        return None
    return f"{(item.get('model_family') or '').lower()}|{name}"


def goal_matches(item: dict, goals: list[str]) -> bool:
    """A goal is a category id, a section id, or suite:N. Any goal matching keeps the item."""
    if not goals:
        return True
    for goal in goals:
        goal = str(goal or "").strip()
        if not goal:
            continue
        if goal.startswith("suite:"):
            try:
                if int(item.get("suite") or 0) == int(goal.split(":", 1)[1]):
                    return True
            except ValueError:
                continue
        elif goal in {item.get("category"), item.get("section")}:
            return True
    return False


def _archived(item: dict, records: dict) -> bool:
    record = records.get(item["id"]) or {}
    return record.get("status") in DONE_STATUSES or bool(record.get("on_nas"))


def _suite_names(suites: list[dict] | None) -> dict[int, str]:
    names = {}
    for row in suites or []:
        try:
            names[int(row.get("n"))] = str(row.get("short") or row.get("title") or "")
        except (TypeError, ValueError):
            continue
    return names


class _Unit:
    """One thing the planner picks or leaves out: an item, or a companion group that loads together."""

    def __init__(self, members: list[dict], order: int, records: dict | None = None):
        self.members = members
        self.order = order
        self.records = records or {}
        lead = next((m for m in members if (m.get("category") or "") == "open_weight_model"), members[0])
        self.lead = lead
        self.key = variant_key(lead)

    @property
    def ids(self) -> list[str]:
        return [m["id"] for m in self.members]

    def rank(self) -> tuple:
        tier = min(TIER_RANK.get(m.get("tier") or "opt", 2) for m in self.members)
        return (tier, int(self.lead.get("suite") or 99), self.order)

    def gb(self) -> float:
        return sum(item_gb(m) for m in self.members)

    def model(self) -> bool:
        return any(is_model(m) for m in self.members)

    def memory(self) -> float:
        return round(sum(memory_needed_gb(m, self.records.get(m["id"])) for m in self.members if is_model(m)), 1)


def plan(
    items: list[dict],
    records: dict | None,
    drive_gb: float,
    vram_gb: float | None = None,
    ram_gb: float | None = None,
    goals: list[str] | None = None,
    include_ids: list[str] | None = None,
    exclude_ids: list[str] | None = None,
    free_gb: float | None = None,
    reserve_pct: float = 5,
    one_variant: bool = True,
    suites: list[dict] | None = None,
    tiers: list[str] | None = None,
    exclude_tags: list[str] | None = None,
) -> dict:
    records = records or {}
    tier_filter = {str(t) for t in tiers or [] if str(t) in TIER_RANK}
    goals = [str(goal) for goal in goals or [] if str(goal).strip()]
    include = [str(i) for i in include_ids or []]
    exclude = {str(i) for i in exclude_ids or []}
    # A tag such as "uncensored" leaves its rows out unless an id asks for one by name.
    skip_tags = {str(tag) for tag in exclude_tags or [] if str(tag).strip()}
    if skip_tags:
        exclude |= {item["id"] for item in items if skip_tags & set(item.get("tags") or []) and item["id"] not in include}
    suite_names = _suite_names(suites)
    by_id = {item["id"]: item for item in items}
    order = {item["id"]: index for index, item in enumerate(items)}

    drive_gb = max(0.0, float(drive_gb or 0))
    reserve_gb = round(drive_gb * max(0.0, float(reserve_pct or 0)) / 100, 1)
    archived_all_gb = sum(item_gb(item) for item in items if _archived(item, records))
    if free_gb is None:
        free = max(0.0, drive_gb - archived_all_gb)
    else:
        free = max(0.0, float(free_gb))
    budget = max(0.0, free - reserve_gb)
    hardware = None
    if vram_gb is not None or ram_gb is not None:
        hardware = round(float(vram_gb or 0) + float(ram_gb or 0), 1)

    # Build units: companion groups load together, so they are picked or left out together.
    units: list[_Unit] = []
    seen_groups: dict[str, _Unit] = {}
    unit_of: dict[str, _Unit] = {}
    for item in items:
        group = item.get("companion_group")
        if group:
            if group in seen_groups:
                seen_groups[group].members.append(item)
                unit_of[item["id"]] = seen_groups[group]
                continue
            unit = _Unit([item], order[item["id"]], records)
            seen_groups[group] = unit
        else:
            unit = _Unit([item], order[item["id"]], records)
        units.append(unit)
        unit_of[item["id"]] = unit
    for unit in units:
        lead = next((m for m in unit.members if (m.get("category") or "") == "open_weight_model"), unit.members[0])
        unit.lead = lead
        unit.key = variant_key(lead)

    forced_units: list[_Unit] = []
    for item_id in include:
        unit = unit_of.get(item_id)
        if unit and unit not in forced_units:
            forced_units.append(unit)

    picks: list[dict] = []
    skipped: list[dict] = []
    picked_units: set[int] = set()
    picked_variant: dict[str, str] = {}
    used = 0.0

    def pick(unit: _Unit, reason: str, forced: bool = False) -> None:
        nonlocal used
        picked_units.add(id(unit))
        if unit.key:
            picked_variant.setdefault(unit.key, unit.lead.get("name") or unit.lead["id"])
        lead_id = unit.lead["id"]
        for member in unit.members:
            archived = _archived(member, records)
            cost = 0.0 if archived else item_gb(member)
            used += cost
            if member["id"] == lead_id or len(unit.members) == 1:
                text = reason
            else:
                text = f"Loads with {unit.lead.get('name')}, so it comes too."
            if archived:
                text += " Already archived, so nothing downloads."
            picks.append({
                "id": member["id"],
                "name": member.get("name"),
                "gb": round(item_gb(member), 3),
                "download_gb": round(cost, 3),
                "archived": archived,
                "forced": forced,
                "reason": text,
            })

    def skip(unit: _Unit, reason: str) -> None:
        for member in unit.members:
            skipped.append({"id": member["id"], "name": member.get("name"), "gb": round(item_gb(member), 3), "reason": reason})

    def cost_of(unit: _Unit) -> float:
        return sum(0.0 if _archived(m, records) else item_gb(m) for m in unit.members)

    def hardware_problem(unit: _Unit) -> str | None:
        if hardware is None or not unit.model():
            return None
        need = unit.memory()
        if need > hardware:
            return f"Needs about {need:g} GB of memory to run, and your GPU plus RAM is {hardware:g} GB."
        return None

    def base_reason(unit: _Unit) -> str:
        tier = TIER_LABEL.get(unit.lead.get("tier") or "opt", "Optional")
        suite = suite_names.get(int(unit.lead.get("suite") or 0))
        text = f"{tier} pick" + (f" in {suite}" if suite else "")
        if hardware is not None and unit.model():
            text += f", runs in about {unit.memory():g} GB of memory"
        return text + "."

    # 1. What the user asked for comes first, whatever the space. It is marked as forced.
    for unit in forced_units:
        if any(member["id"] in exclude for member in unit.members):
            continue
        if any(m.get("method") == "manual" for m in unit.members):
            skip(unit, "Downloaded by hand from its official page, so the planner cannot queue it.")
            picked_units.add(id(unit))
            continue
        pick(unit, "You asked for it.", forced=True)

    # 2. Everything else, best first.
    candidates = [unit for unit in units if id(unit) not in picked_units]
    candidates.sort(key=lambda u: u.rank())
    # Variant groups: try members in preference order when the group's best member comes up.
    groups: dict[str, list[_Unit]] = {}
    for unit in candidates:
        if unit.key:
            groups.setdefault(unit.key, []).append(unit)

    def variant_order(unit: _Unit) -> tuple:
        tier = min(TIER_RANK.get(m.get("tier") or "opt", 2) for m in unit.members)
        archived = all(_archived(m, records) for m in unit.members)
        return (0 if archived else 1, tier, round(cost_of(unit), 3), unit.order)

    handled: set[int] = set()
    for unit in candidates:
        if id(unit) in handled:
            continue
        if one_variant and unit.key and len(groups.get(unit.key, [])) > 1:
            family = sorted(groups[unit.key], key=variant_order)
            for member_unit in family:
                handled.add(id(member_unit))
            already = picked_variant.get(unit.key)
            chosen = None
            notes: dict[int, str] = {}
            for member_unit in family:
                problem = _unit_problem(member_unit, goals, exclude, tier_filter)
                if problem:
                    notes[id(member_unit)] = problem
                    continue
                if already:
                    notes[id(member_unit)] = f"Another variant of this model is already in the plan: {already}."
                    continue
                if chosen:
                    notes[id(member_unit)] = f"One variant per model, and {chosen.lead.get('name')} was picked."
                    continue
                hw = hardware_problem(member_unit)
                if hw:
                    notes[id(member_unit)] = hw
                    continue
                cost = cost_of(member_unit)
                if used + cost > budget + 1e-9:
                    notes[id(member_unit)] = _space_reason(cost, budget - used)
                    continue
                chosen = member_unit
            for member_unit in family:
                if member_unit is chosen:
                    reason = base_reason(member_unit)
                    larger = [u for u in family if u is not chosen and item_gb(u.lead) > item_gb(chosen.lead)]
                    if larger and hardware is not None:
                        reason = reason[:-1] + ", the variant that fits your hardware and space."
                    elif len(family) > 1:
                        reason = reason[:-1] + ", the best variant of this model that fits."
                    pick(member_unit, reason)
                else:
                    skip(member_unit, notes.get(id(member_unit)) or "Left out.")
            continue
        handled.add(id(unit))
        problem = _unit_problem(unit, goals, exclude, tier_filter)
        if problem:
            skip(unit, problem)
            continue
        if unit.key and unit.key in picked_variant and one_variant:
            skip(unit, f"Another variant of this model is already in the plan: {picked_variant[unit.key]}.")
            continue
        hw = hardware_problem(unit)
        if hw:
            skip(unit, hw)
            continue
        cost = cost_of(unit)
        if used + cost > budget + 1e-9:
            skip(unit, _space_reason(cost, budget - used))
            continue
        pick(unit, base_reason(unit))

    picks.sort(key=lambda row: order.get(row["id"], 10**9))
    skipped.sort(key=lambda row: order.get(row["id"], 10**9))
    total_gb = round(sum(row["gb"] for row in picks), 1)
    download_gb = round(sum(row["download_gb"] for row in picks), 1)
    fits = download_gb <= budget + 1e-6
    leftover = round(budget - download_gb, 1)
    if not picks:
        summary = "Nothing fits these settings."
    elif fits:
        summary = f"{len(picks)} items, {download_gb:g} GB to download, {max(leftover, 0):g} GB left after the reserve."
    else:
        summary = f"{len(picks)} items, {download_gb:g} GB to download, which is {abs(leftover):g} GB more than the space left."
    return {
        "items": picks,
        "item_ids": [row["id"] for row in picks],
        "download_ids": [row["id"] for row in picks if not row["archived"]],
        "total_gb": total_gb,
        "download_gb": download_gb,
        "fits": fits,
        "leftover_gb": leftover,
        "budget_gb": round(budget, 1),
        "reserve_gb": reserve_gb,
        "drive_gb": round(drive_gb, 1),
        "free_gb": round(free, 1),
        "hardware_gb": hardware,
        "skipped": skipped,
        "summary": summary,
        "unknown_ids": [i for i in include if i not in by_id],
    }


def _unit_problem(unit: _Unit, goals: list[str], exclude: set[str], tiers: set[str] | None = None) -> str | None:
    if any(member["id"] in exclude for member in unit.members):
        return "You left it out."
    if tiers and not any((member.get("tier") or "opt") in tiers for member in unit.members):
        return "Not in the tiers you picked."
    if any(member.get("method") == "manual" for member in unit.members):
        return "Downloaded by hand from its official page, so the planner cannot queue it."
    if not any(goal_matches(member, goals) for member in unit.members):
        return "Not part of the goals you picked."
    return None


def _space_reason(cost: float, left: float) -> str:
    return f"Needs {cost:g} GB and only {max(left, 0):.1f} GB is left in the plan."
