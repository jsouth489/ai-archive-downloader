"""Hardware fit for Plan a drive: detect RAM, VRAM and disk, then label each model.

comfortable: the model needs at most 70 percent of GPU memory plus RAM.
tight: it fits, but uses more than 70 percent of that pool.
too large: it needs more memory than the pool, or more disk than is free.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from app.planner import is_model, item_gb, memory_needed_gb

COMFORTABLE = 0.70


def detect_ram_gb() -> float | None:
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        size = os.sysconf("SC_PAGE_SIZE")
        if pages > 0 and size > 0:
            return round(pages * size / 1e9, 1)
    except (AttributeError, ValueError, OSError):
        pass
    if os.name == "nt":
        try:
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MemoryStatus()
            status.dwLength = ctypes.sizeof(MemoryStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
                return round(status.ullTotalPhys / 1e9, 1)
        except Exception:  # noqa: BLE001
            return None
    return None


def detect_vram_gb(runner=None) -> float | None:
    binary = shutil.which("nvidia-smi") or shutil.which("nvidia-smi.exe")
    if not binary:
        return None
    run = runner or (lambda argv: subprocess.run(argv, capture_output=True, text=True, timeout=8, check=False))  # noqa: S603
    try:
        done = run([binary, "--query-gpu=memory.total", "--format=csv,noheader,nounits"])
    except (OSError, subprocess.TimeoutExpired):
        return None
    if getattr(done, "returncode", 1) != 0:
        return None
    values = []
    for line in (done.stdout or "").splitlines():
        try:
            values.append(float(line.strip().split()[0]))
        except (ValueError, IndexError):
            continue
    if not values:
        return None
    # nvidia-smi reports MiB.
    return round(max(values) / 1024, 1)


def detect_disk_gb(path: str | Path | None) -> dict:
    if not path:
        return {"total_gb": None, "free_gb": None}
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return {"total_gb": None, "free_gb": None}
    return {"total_gb": round(usage.total / 1e9, 1), "free_gb": round(usage.free / 1e9, 1)}


def detect_hardware(archive_dir: str | Path | None = None, runner=None) -> dict:
    disk = detect_disk_gb(archive_dir)
    return {
        "ram_gb": detect_ram_gb(),
        "vram_gb": detect_vram_gb(runner),
        "disk_gb": disk["total_gb"],
        "free_gb": disk["free_gb"],
        "source": "detected",
    }


def fit_label(need_gb: float | None, pool_gb: float | None, disk_need_gb: float | None = None, free_gb: float | None = None) -> str:
    if free_gb is not None and disk_need_gb is not None and disk_need_gb > free_gb:
        return "too large"
    if need_gb is None or pool_gb is None or pool_gb <= 0:
        return "unknown"
    if need_gb > pool_gb:
        return "too large"
    if need_gb > pool_gb * COMFORTABLE:
        return "tight"
    return "comfortable"


def advise_item(item: dict, record: dict | None, ram_gb: float | None, vram_gb: float | None, free_gb: float | None) -> dict:
    pool = None
    if ram_gb is not None or vram_gb is not None:
        pool = float(ram_gb or 0) + float(vram_gb or 0)
    need = memory_needed_gb(item, record) if is_model(item) else None
    disk_need = item_gb(item)
    label = fit_label(need, pool, disk_need, free_gb) if is_model(item) else (
        "too large" if free_gb is not None and disk_need > free_gb else "comfortable"
    )
    reason = _reason(label, need, pool, disk_need, free_gb, is_model(item))
    return {
        "id": item.get("id"),
        "name": item.get("name"),
        "fit": label,
        "need_gb": need,
        "disk_gb": disk_need,
        "reason": reason,
    }


def advise_plan(items: list[dict], records: dict, ram_gb: float | None, vram_gb: float | None, free_gb: float | None) -> list[dict]:
    return [advise_item(item, records.get(item["id"]), ram_gb, vram_gb, free_gb) for item in items]


def _reason(label: str, need: float | None, pool: float | None, disk_need: float, free_gb: float | None, model: bool) -> str:
    if label == "too large" and free_gb is not None and disk_need > free_gb:
        return f"Needs about {disk_need:g} GB of disk, and {free_gb:g} GB is free."
    if not model:
        return "Not a model, so memory is not a limit."
    if pool is None:
        return "Enter RAM or GPU memory to see how this model fits."
    if need is None:
        return "Memory need is unknown for this row."
    if label == "too large":
        return f"Needs about {need:g} GB of memory, and this computer has {pool:g} GB."
    if label == "tight":
        return f"Fits in {pool:g} GB, but needs about {need:g} GB, so it will be tight."
    return f"Comfortable: needs about {need:g} GB of {pool:g} GB."
