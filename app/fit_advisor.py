"""Hardware fit for Plan a drive: detect RAM, VRAM and disk, then label each model.

comfortable: the model needs at most 70 percent of the memory pool.
tight: it fits, but uses more than 70 percent of that pool, or it fits only by spilling into RAM.
too large: it needs more memory than the pool, or more disk than is free.

GPU-only fit uses graphics memory alone. GPU+RAM fit uses graphics memory plus system RAM,
except on Apple Silicon, where unified memory is one pool.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from app.planner import is_model, item_gb, memory_needed_gb

COMFORTABLE = 0.70
DEFAULT_CONTEXT = 4096
KV_ELEMENT_BYTES = 2  # llama.cpp stores the KV cache in F16 by default.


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


def _run_cmd(runner, argv):
    run = runner or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=8, check=False))  # noqa: S603
    try:
        return run(argv)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _nvidia_vram_gb(runner=None, which=None) -> float | None:
    which = which or shutil.which
    binary = which("nvidia-smi") or which("nvidia-smi.exe")
    if not binary:
        return None
    done = _run_cmd(runner, [binary, "--query-gpu=memory.total", "--format=csv,noheader,nounits"])
    if done is None or getattr(done, "returncode", 1) != 0:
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


def _apple_unified_gb(runner=None, system=None, machine=None) -> float | None:
    system = sys.platform if system is None else system
    machine = platform.machine() if machine is None else machine
    if str(system).lower() not in {"darwin", "macos"}:
        return None
    if str(machine).lower() not in {"arm64", "aarch64"}:
        return None
    done = _run_cmd(runner, ["sysctl", "-n", "hw.memsize"])
    if done is not None and getattr(done, "returncode", 1) == 0:
        try:
            raw = float((done.stdout or "").strip().split()[0])
            if raw > 0:
                gb = raw / 1024**3 if raw > 10_000 else raw
                return round(gb, 1)
        except (ValueError, IndexError):
            pass
    return detect_ram_gb()


def _parse_amd_bytes(text: str) -> list[float]:
    values = []
    for line in (text or "").splitlines():
        lower = line.lower()
        if "vram total memory" not in lower and "vram total" not in lower:
            if "," in line and "card" in lower:
                parts = [part.strip() for part in line.split(",")]
                for part in parts[1:]:
                    try:
                        number = float(part)
                    except ValueError:
                        continue
                    if number > 0:
                        values.append(number)
                        break
            continue
        digits = "".join(ch if ch.isdigit() or ch == "." else " " for ch in line)
        for token in digits.split():
            try:
                number = float(token)
            except ValueError:
                continue
            if number > 0:
                values.append(number)
                break
    return values


def _amd_rocm_vram_gb(runner=None, which=None) -> float | None:
    which = which or shutil.which
    binary = which("rocm-smi") or which("rocm-smi.exe")
    if not binary:
        return None
    done = _run_cmd(runner, [binary, "--showmeminfo", "vram"])
    if done is None or getattr(done, "returncode", 1) != 0:
        done = _run_cmd(runner, [binary, "--showmeminfo", "vram", "--csv"])
    if done is None or getattr(done, "returncode", 1) != 0:
        return None
    values = _parse_amd_bytes(done.stdout or "")
    if not values:
        return None
    biggest = max(values)
    gb = biggest / 1024**3 if biggest > 10_000 else biggest
    return round(gb, 1)


def _amd_sysfs_vram_gb(sysfs_root: str | Path | None = None) -> float | None:
    root = Path(sysfs_root) if sysfs_root is not None else Path("/sys/class/drm")
    if not root.is_dir():
        return None
    values = []
    try:
        cards = sorted(root.glob("card[0-9]*"))
    except OSError:
        return None
    for card in cards:
        if not card.name[4:].isdigit():
            continue
        path = card / "device" / "mem_info_vram_total"
        try:
            raw = float(path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            continue
        if raw > 0:
            values.append(raw)
    if not values:
        return None
    return round(max(values) / 1024**3, 1)


def detect_vram_gb(runner=None, *, which=None, system=None, machine=None, sysfs_root=None) -> float | None:
    nvidia = _nvidia_vram_gb(runner, which)
    if nvidia:
        return nvidia
    apple = _apple_unified_gb(runner, system, machine)
    if apple:
        return apple
    amd = _amd_rocm_vram_gb(runner, which)
    if amd:
        return amd
    return _amd_sysfs_vram_gb(sysfs_root)


def detect_gpu_kind(runner=None, *, which=None, system=None, machine=None, sysfs_root=None) -> str | None:
    which = which or shutil.which
    if (which("nvidia-smi") or which("nvidia-smi.exe")) and _nvidia_vram_gb(runner, which):
        return "nvidia"
    if _apple_unified_gb(runner, system, machine):
        return "apple"
    if _amd_rocm_vram_gb(runner, which) or _amd_sysfs_vram_gb(sysfs_root):
        return "amd"
    return None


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
    kind = detect_gpu_kind(runner)
    return {
        "ram_gb": detect_ram_gb(),
        "vram_gb": detect_vram_gb(runner),
        "disk_gb": disk["total_gb"],
        "free_gb": disk["free_gb"],
        "gpu": kind,
        "unified_memory": kind == "apple",
        "source": "detected",
    }


def kv_cache_gb(header: dict | None, context_length: int | None = None) -> float | None:
    """KV-cache size from GGUF attention metadata, in GB. None when the header is incomplete."""
    header = header or {}
    try:
        layers = int(header.get("block_count") or 0)
        heads = int(header.get("head_count") or 0)
        kv_heads = int(header.get("head_count_kv") or heads or 0)
        embedding = int(header.get("embedding_length") or 0)
        key_len = int(header.get("key_length") or 0)
        value_len = int(header.get("value_length") or 0)
        model_ctx = int(header.get("context_length") or 0)
    except (TypeError, ValueError):
        return None
    if layers <= 0 or kv_heads <= 0:
        return None
    if key_len <= 0:
        if heads <= 0 or embedding <= 0:
            return None
        key_len = embedding // heads
    if value_len <= 0:
        value_len = key_len
    if key_len <= 0 or value_len <= 0:
        return None
    ctx = int(context_length or DEFAULT_CONTEXT)
    if model_ctx > 0:
        ctx = min(ctx, model_ctx)
    nbytes = layers * ctx * kv_heads * (key_len + value_len) * KV_ELEMENT_BYTES
    return round(nbytes / 1e9, 3)


def _header_from(item: dict, record: dict | None) -> dict:
    for stored in ((record or {}).get("hardware"), item.get("hardware")):
        if isinstance(stored, dict) and stored.get("block_count"):
            return stored
    return {}


def memory_need_gb(item: dict, record: dict | None = None) -> float | None:
    """Weights plus a KV-cache estimate when GGUF metadata is present, else the size factor."""
    if not is_model(item):
        return None
    kv = kv_cache_gb(_header_from(item, record))
    if kv is not None:
        return round(item_gb(item) + kv, 1)
    return memory_needed_gb(item, record)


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


def _combined_pool(ram_gb: float | None, vram_gb: float | None, unified_memory: bool) -> float | None:
    if unified_memory:
        pool = vram_gb if vram_gb is not None else ram_gb
        return float(pool) if pool is not None else None
    if ram_gb is None and vram_gb is None:
        return None
    return float(ram_gb or 0) + float(vram_gb or 0)


def _overall_fit(gpu_fit: str, gpu_ram_fit: str, disk_label: str | None) -> str:
    if disk_label == "too large":
        return "too large"
    if gpu_fit == "comfortable":
        return "comfortable"
    if gpu_ram_fit == "too large":
        return "too large"
    if gpu_ram_fit == "unknown" and gpu_fit == "unknown":
        return "unknown"
    if gpu_fit == "too large" and gpu_ram_fit in {"comfortable", "tight"}:
        return "tight"
    if gpu_fit == "tight" or gpu_ram_fit == "tight":
        return "tight"
    if gpu_ram_fit == "comfortable":
        return "comfortable" if gpu_fit in {"comfortable", "unknown"} else "tight"
    return gpu_ram_fit if gpu_ram_fit != "unknown" else gpu_fit


def advise_item(
    item: dict,
    record: dict | None,
    ram_gb: float | None,
    vram_gb: float | None,
    free_gb: float | None,
    unified_memory: bool = False,
) -> dict:
    need = memory_need_gb(item, record) if is_model(item) else None
    disk_need = item_gb(item)
    disk_label = "too large" if free_gb is not None and disk_need > free_gb else None
    gpu_pool = float(vram_gb) if vram_gb is not None else None
    ram_pool = _combined_pool(ram_gb, vram_gb, unified_memory)
    if is_model(item):
        gpu_fit = fit_label(need, gpu_pool)
        gpu_ram_fit = fit_label(need, ram_pool)
        label = _overall_fit(gpu_fit, gpu_ram_fit, disk_label)
    else:
        gpu_fit = "comfortable"
        gpu_ram_fit = "comfortable"
        label = "too large" if disk_label == "too large" else "comfortable"
    pool = ram_pool
    reason = _reason(label, need, pool, disk_need, free_gb, is_model(item), gpu_fit, gpu_ram_fit, gpu_pool)
    kv = kv_cache_gb(_header_from(item, record)) if is_model(item) else None
    return {
        "id": item.get("id"),
        "name": item.get("name"),
        "fit": label,
        "gpu_fit": gpu_fit,
        "gpu_ram_fit": gpu_ram_fit,
        "need_gb": need,
        "kv_gb": kv,
        "disk_gb": disk_need,
        "reason": reason,
    }


def advise_plan(
    items: list[dict],
    records: dict,
    ram_gb: float | None,
    vram_gb: float | None,
    free_gb: float | None,
    unified_memory: bool = False,
) -> list[dict]:
    return [advise_item(item, records.get(item["id"]), ram_gb, vram_gb, free_gb, unified_memory) for item in items]


def _reason(
    label: str,
    need: float | None,
    pool: float | None,
    disk_need: float,
    free_gb: float | None,
    model: bool,
    gpu_fit: str,
    gpu_ram_fit: str,
    gpu_pool: float | None,
) -> str:
    if label == "too large" and free_gb is not None and disk_need > free_gb:
        return f"Needs about {disk_need:g} GB of disk, and {free_gb:g} GB is free."
    if not model:
        return "Not a model, so memory is not a limit."
    if pool is None:
        return "Enter RAM or GPU memory to see how this model fits."
    if need is None:
        return "Memory need is unknown for this row."
    spill = ""
    if gpu_pool is not None and gpu_fit == "too large" and gpu_ram_fit in {"comfortable", "tight"}:
        spill = f" GPU only is too large for {gpu_pool:g} GB, so it would spill into system RAM."
    if label == "too large":
        return f"Needs about {need:g} GB of memory, and this computer has {pool:g} GB."
    if label == "tight":
        return f"Fits in {pool:g} GB, but needs about {need:g} GB, so it will be tight.{spill}"
    return f"Comfortable: needs about {need:g} GB of {pool:g} GB."
