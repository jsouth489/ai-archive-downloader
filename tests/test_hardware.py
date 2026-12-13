"""P1-6: parameter count, quantization and a VRAM class, without rewriting the catalog."""

import json
import struct

from app.hardware import describe, from_inspect, matches, params_from_text, quant_from_text, read_gguf_header, scan_local, vram_class
from tests.conftest import CATALOG


def _gguf(path, file_type=15, arch="llama", blocks=32, size_label="8B"):
    def text(value: str) -> bytes:
        raw = value.encode()
        return struct.pack("<Q", len(raw)) + raw

    kv = [
        (text("general.architecture"), 8, text(arch)),
        (text("general.size_label"), 8, text(size_label)),
        (text(f"{arch}.block_count"), 4, struct.pack("<I", blocks)),
        (text("general.file_type"), 4, struct.pack("<I", file_type)),
    ]
    body = b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", len(kv))
    for key, kind, value in kv:
        body += key + struct.pack("<I", kind) + value
    path.write_bytes(body + b"\0" * 4096)


def test_gguf_header_gives_a_quant_label(tmp_path):
    path = tmp_path / "model.gguf"
    _gguf(path)
    header = read_gguf_header(path)
    assert header["quant"] == "Q4_K_M"
    assert header["architecture"] == "llama"
    assert header["block_count"] == 32
    assert read_gguf_header(tmp_path / "missing.gguf") == {}
    (tmp_path / "junk.gguf").write_bytes(b"not a gguf")
    assert read_gguf_header(tmp_path / "junk.gguf") == {}


def test_card_safetensors_total_gives_params():
    block = from_inspect({"id": "org/thing", "safetensors": {"total": 7_610_000_000}}, "thing", [], 15.2)
    assert block["params_b"] == 7.61
    assert block["source"] == "huggingface"
    assert block["vram_gb"] == 18.2


def test_names_give_params_and_quant():
    assert params_from_text("Qwen4-35B-A3B Q4_K_M GGUF") == 35.0
    assert params_from_text("gpt-oss-120b") == 120.0
    assert params_from_text("SmolLM 360M") == 0.36
    assert quant_from_text("GLM-5.3-Flash UD-Q2_K_XL GGUF") == "UD-Q2_K_XL"
    assert quant_from_text("Plain model") == ""
    assert vram_class(22.8) == 24 and vram_class(500) is None


def test_filter_matches_q4_family_and_vram_ceiling():
    q4 = describe({"category": "open_weight_model", "name": "Thing 8B Q4_K_M GGUF", "gb": 5})
    assert q4["quant_family"] == "Q4"
    assert matches(q4, "Q4", 8) and matches(q4, "Q4_K_M", None)
    assert not matches(q4, "Q8", None)
    assert not matches(q4, None, 4)
    assert describe({"category": "tool", "name": "A tool 8B"}) == {}


def test_catalog_is_not_rewritten_and_tiers_are_unchanged():
    rows = json.loads(CATALOG.read_text(encoding="utf-8"))["items"]
    assert {row.get("tier") for row in rows} <= {"core", "crown", "opt"}
    assert not any("hardware" in row or "params_b" in row for row in rows)


def test_items_api_filters_by_quant_and_vram(client):
    every = client.get("/api/items").json()["items"]
    assert any(row["hardware"] for row in every)
    q4 = client.get("/api/items", params={"quant": "Q4", "vram_max": 24}).json()["items"]
    assert q4
    for row in q4:
        assert row["hardware"]["quant_family"] == "Q4"
        assert row["hardware"]["vram_gb"] <= 24


def test_local_scan_reads_a_finished_gguf(tmp_path):
    folder = tmp_path / "01-llms" / "thing"
    folder.mkdir(parents=True)
    _gguf(folder / "thing-Q4_K_M.gguf")
    item = {"category": "open_weight_model", "relpath": "01-llms/thing", "name": "Thing"}
    found = scan_local(item, str(tmp_path))
    assert found["quant"] == "Q4_K_M" and found["params_b"] == 8.0 and found["source"] == "gguf header"
    assert describe(item, {"hardware": found})["source"] == "gguf header"
