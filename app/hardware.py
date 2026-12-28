"""Parameter count, quantization and a VRAM class for a model row.

Values come from, in order: what inspect stored on a custom item, what a scan of a
completed local GGUF stored on the state record, then an estimate from the row's name,
file patterns and size. Unknown stays blank. catalog.json is never rewritten.
A GGUF header is read only from a file that is already on disk; nothing downloads for it.
"""

from __future__ import annotations

import re
import struct
from pathlib import Path

from app.planner import is_model, memory_needed_gb

# GGUF general.file_type values (llama.cpp LLAMA_FTYPE). Only the common ones are named.
GGUF_FILE_TYPES = {
    0: "F32",
    1: "F16",
    2: "Q4_0",
    3: "Q4_1",
    7: "Q8_0",
    8: "Q5_0",
    9: "Q5_1",
    10: "Q2_K",
    11: "Q3_K_S",
    12: "Q3_K_M",
    13: "Q3_K_L",
    14: "Q4_K_S",
    15: "Q4_K_M",
    16: "Q5_K_S",
    17: "Q5_K_M",
    18: "Q6_K",
    19: "IQ2_XXS",
    20: "IQ2_XS",
    21: "Q2_K_S",
    22: "IQ3_XS",
    23: "IQ3_XXS",
    24: "IQ1_S",
    25: "IQ4_NL",
    26: "IQ3_S",
    27: "IQ3_M",
    28: "IQ2_S",
    29: "IQ2_M",
    30: "IQ4_XS",
    31: "IQ1_M",
    32: "BF16",
}
HEADER_BYTES = 16_777_216

_QUANT_LABEL = re.compile(
    r"(?<![A-Za-z0-9])(UD-Q[0-9]_K(?:_[A-Z]+)?|I?Q[1-8]_(?:K_[A-Z]+|K|[0-9]|[A-Z]+(?:_[A-Z]+)?)|AWQ|GPTQ|EXL2|NVFP4|FP4|FP8|INT4|INT8|MLX|BF16|FP16|F16|FP32)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_PARAMS = re.compile(r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*([BM])(?![A-Za-z0-9])", re.IGNORECASE)
_ACTIVE = re.compile(r"-A\d+(?:\.\d+)?B", re.IGNORECASE)

# VRAM classes, in GB. The class is the smallest card that holds the estimate.
VRAM_CLASSES = (8, 12, 16, 24, 32, 48, 80, 96, 128, 192)


def quant_from_text(text: str) -> str:
    match = _QUANT_LABEL.search(text or "")
    if not match:
        return ""
    label = match.group(1).upper()
    return "FP16" if label == "F16" else label


def params_from_text(text: str) -> float | None:
    cleaned = _ACTIVE.sub("", text or "")
    best = None
    for number, unit in _PARAMS.findall(cleaned):
        value = float(number) / (1000 if unit.upper() == "M" else 1)
        if best is None or value > best:
            best = value
    return round(best, 2) if best is not None else None


def vram_class(vram_gb: float | None) -> int | None:
    if not vram_gb:
        return None
    for size in VRAM_CLASSES:
        if vram_gb <= size:
            return size
    return None


def quant_family(quant: str) -> str:
    """Q4_K_M, IQ4_XS and UD-Q4_K_XL all filter as Q4."""
    match = re.search(r"Q([1-8])", quant or "", re.IGNORECASE)
    if match and not (quant or "").upper().startswith(("FP", "INT", "NVFP")):
        return f"Q{match.group(1)}"
    return (quant or "").upper()


def params_from_card(model: dict) -> float | None:
    """Hugging Face model info: safetensors.total is the parameter count."""
    safetensors = model.get("safetensors") if isinstance(model, dict) else None
    total = safetensors.get("total") if isinstance(safetensors, dict) else None
    if isinstance(total, (int, float)) and total > 0:
        return round(total / 1e9, 2)
    return None


def from_inspect(model: dict, name: str, files: list[dict], gb: float) -> dict:
    """Hardware block for an inspect response. Blank values stay blank."""
    text = " ".join([name or "", str((model or {}).get("id") or "")] + [str(row.get("path") or "") for row in files[:40]])
    params = params_from_card(model) or params_from_text(name or str((model or {}).get("id") or ""))
    quant = quant_from_text(name) or quant_from_text(text)
    vram = _estimate_vram(gb, quant)
    return _block(params, quant, vram, "huggingface" if params_from_card(model) else "estimate")


def describe(item: dict, record: dict | None = None) -> dict:
    """The hardware fields shown for a row. Never raises."""
    if not is_model(item):
        return {}
    for stored, source in (((record or {}).get("hardware"), None), (item.get("hardware"), None)):
        if isinstance(stored, dict) and any(stored.get(key) for key in ("params_b", "quant", "vram_gb")):
            return _block(stored.get("params_b"), stored.get("quant") or "", stored.get("vram_gb"), stored.get("source") or source or "stored")
    text = " ".join([str(item.get("name") or ""), str(item.get("src") or "")] + [str(part) for part in item.get("include") or []])
    quant = quant_from_text(item.get("name") or "") or quant_from_text(text)
    params = params_from_text(item.get("name") or "") or params_from_text(item.get("src") or "")
    vram = memory_needed_gb(item) or None
    return _block(params, quant, vram, "estimate")


def _estimate_vram(gb: float, quant: str) -> float | None:
    if not gb:
        return None
    full = quant.upper() in {"", "BF16", "FP16", "FP32"}
    return round(gb * (1.2 if full else 1.1), 1)


def _block(params, quant: str, vram, source: str) -> dict:
    try:
        params_value = round(float(params), 2) if params else None
    except (TypeError, ValueError):
        params_value = None
    try:
        vram_value = round(float(vram), 1) if vram else None
    except (TypeError, ValueError):
        vram_value = None
    return {
        "params_b": params_value,
        "quant": quant or "",
        "quant_family": quant_family(quant) if quant else "",
        "vram_gb": vram_value,
        "vram_class": vram_class(vram_value),
        "source": source,
    }


def matches(hardware: dict, quant: str | None, vram_max: float | None) -> bool:
    if quant:
        wanted = quant.strip().upper()
        have = (hardware.get("quant") or "").upper()
        if not have or (have != wanted and hardware.get("quant_family") != wanted):
            return False
    if vram_max is not None:
        need = hardware.get("vram_gb")
        if need is None or need > vram_max:
            return False
    return True


# GGUF header reading. Metadata and tensor infos from a local file, never the weights.

_GGUF_TYPES = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?", 10: "<Q", 11: "<q", 12: "<d"}


class _Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def take(self, size: int) -> bytes:
        if self.pos + size > len(self.data):
            raise ValueError("header is longer than the bytes read")
        chunk = self.data[self.pos:self.pos + size]
        self.pos += size
        return chunk

    def unpack(self, fmt: str):
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))[0]

    def string(self) -> str:
        length = self.unpack("<Q")
        if length > 65536:
            raise ValueError("string too long")
        return self.take(length).decode("utf-8", "replace")

    def value(self, kind: int):
        if kind in _GGUF_TYPES:
            return self.unpack(_GGUF_TYPES[kind])
        if kind == 8:
            return self.string()
        if kind == 9:
            inner = self.unpack("<I")
            count = self.unpack("<Q")
            if count > 1_000_000:
                raise ValueError("array too long")
            return [self.value(inner) for _ in range(count)]
        raise ValueError(f"unknown GGUF value type {kind}")


def _keep_gguf_value(found: dict, key: str, value) -> None:
    if key == "general.architecture":
        found["architecture"] = value
    elif key == "general.file_type":
        found["file_type"] = int(value)
    elif key.endswith(".block_count"):
        found["block_count"] = int(value)
    elif key.endswith(".attention.head_count_kv"):
        found["head_count_kv"] = int(value)
    elif key.endswith(".attention.head_count"):
        found["head_count"] = int(value)
    elif key.endswith(".embedding_length"):
        found["embedding_length"] = int(value)
    elif key.endswith(".context_length"):
        found["context_length"] = int(value)
    elif key.endswith(".attention.key_length"):
        found["key_length"] = int(value)
    elif key.endswith(".attention.value_length"):
        found["value_length"] = int(value)
    elif key == "general.size_label":
        found["size_label"] = str(value)


def _tensor_params(reader: _Reader, tensor_count: int) -> int | None:
    if tensor_count <= 0 or tensor_count > 1_000_000:
        return None
    total = 0
    for _ in range(tensor_count):
        reader.string()
        dims = reader.unpack("<I")
        if dims > 8:
            raise ValueError("too many tensor dimensions")
        count = 1
        for _ in range(dims):
            count *= int(reader.unpack("<Q"))
        reader.unpack("<I")  # ggml type
        reader.unpack("<Q")  # offset
        total += count
    return total if total > 0 else None


def read_gguf_header(path: str | Path, limit: int = HEADER_BYTES) -> dict:
    """Architecture, quant, attention metadata and parameter count from a GGUF header. {} when unreadable."""
    from app.paths import long_path

    try:
        with open(long_path(str(path)), "rb") as handle:
            data = handle.read(limit)
    except OSError:
        return {}
    if data[:4] != b"GGUF":
        return {}
    reader = _Reader(data)
    found: dict = {}
    tensor_count = 0
    kv_complete = False
    try:
        reader.take(4)
        version = reader.unpack("<I")
        if version < 2:
            return {}
        tensor_count = int(reader.unpack("<Q"))
        pairs = reader.unpack("<Q")
        for _ in range(min(pairs, 100_000)):
            key = reader.string()
            kind = reader.unpack("<I")
            value = reader.value(kind)
            _keep_gguf_value(found, key, value)
        kv_complete = True
        params = _tensor_params(reader, tensor_count)
        if params:
            found["params"] = params
    except (ValueError, struct.error):
        pass  # keep what was read before the header ran past the bytes read
    if "file_type" in found:
        found["quant"] = GGUF_FILE_TYPES.get(found["file_type"], f"type {found['file_type']}")
    if kv_complete:
        found["tensor_count"] = tensor_count
    return found


def scan_local(item: dict, base_dir: str) -> dict | None:
    """Hardware from the largest local GGUF of a completed item, or None."""
    from app.paths import join_path

    rel = item.get("relpath") or ""
    if not rel:
        return None
    root = Path(join_path(base_dir, rel))
    try:
        candidates = [root] if root.is_file() else sorted(root.rglob("*.gguf"), key=lambda path: path.stat().st_size, reverse=True)
    except OSError:
        return None
    for path in candidates[:3]:
        if path.suffix.lower() != ".gguf" or "mmproj" in path.name.lower():
            continue
        header = read_gguf_header(path)
        if not header.get("quant"):
            continue
        try:
            gb = path.stat().st_size / 1e9
        except OSError:
            gb = 0
        if header.get("params"):
            params = round(int(header["params"]) / 1e9, 2)
        else:
            params = params_from_text(header.get("size_label") or "") or params_from_text(item.get("name") or "")
        block = _block(params, header["quant"], _estimate_vram(gb, header["quant"]), "gguf header")
        block["architecture"] = header.get("architecture") or ""
        for key in ("block_count", "head_count", "head_count_kv", "embedding_length", "context_length", "key_length", "value_length"):
            if header.get(key) is not None:
                block[key] = header[key]
        return block
    return None
