"""Hardware Fit Advisor: free disk, KV-cache memory, GPU-only vs GPU+RAM, and GPU detection."""

import struct
from types import SimpleNamespace

from app.drive_recipes import plan_recipe
from app.fit_advisor import advise_item, detect_vram_gb, kv_cache_gb
from app.hardware import read_gguf_header, scan_local


def _gguf(path, *, file_type=15, arch="llama", blocks=32, size_label="8B", heads=32, kv_heads=8, embd=4096, context=8192, tensors=None):
    def text(value: str) -> bytes:
        raw = value.encode()
        return struct.pack("<Q", len(raw)) + raw

    kv = [
        (text("general.architecture"), 8, text(arch)),
        (text("general.size_label"), 8, text(size_label)),
        (text(f"{arch}.block_count"), 4, struct.pack("<I", blocks)),
        (text(f"{arch}.attention.head_count"), 4, struct.pack("<I", heads)),
        (text(f"{arch}.attention.head_count_kv"), 4, struct.pack("<I", kv_heads)),
        (text(f"{arch}.embedding_length"), 4, struct.pack("<I", embd)),
        (text(f"{arch}.context_length"), 4, struct.pack("<I", context)),
        (text("general.file_type"), 4, struct.pack("<I", file_type)),
    ]
    tensors = list(tensors or [])
    body = b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", len(tensors)) + struct.pack("<Q", len(kv))
    for key, kind, value in kv:
        body += key + struct.pack("<I", kind) + value
    for name, dims in tensors:
        body += text(name) + struct.pack("<I", len(dims))
        for dim in dims:
            body += struct.pack("<Q", dim)
        body += struct.pack("<I", 1) + struct.pack("<Q", 0)
    path.write_bytes(body + b"\0" * 4096)


def test_recipe_hardware_fit_uses_remaining_space_not_drive_size():
    items = [
        {"id": "held", "name": "Already archived notes", "category": "knowledge_datasets", "gb": 80},
    ]
    recipe = {
        "id": "tiny",
        "title": "Tiny",
        "drive_gb": 100,
        "vram_gb": 24,
        "ram_gb": 64,
        "goals": [],
        "one_variant": False,
    }
    empty = plan_recipe(recipe, items, {})
    assert empty["hardware_fit"] != "too large"
    partial = plan_recipe(recipe, items, {"held": {"status": "completed"}})
    assert partial["free_gb"] == 20
    assert partial["hardware_fit"] == "too large"


def test_kv_cache_uses_gguf_heads_and_default_context():
    header = {
        "block_count": 32,
        "head_count": 32,
        "head_count_kv": 8,
        "embedding_length": 4096,
        "context_length": 8192,
    }
    # 32 layers * 4096 ctx * 8 kv heads * (128+128) * 2 bytes = 536870912
    assert kv_cache_gb(header) == round(536_870_912 / 1e9, 3)
    shorter = dict(header, context_length=2048)
    assert kv_cache_gb(shorter) == round(268_435_456 / 1e9, 3)


def test_gpu_only_spill_is_not_a_comfortable_gpu_fit(tmp_path):
    path = tmp_path / "spill.gguf"
    _gguf(path, tensors=[("token_embd.weight", (4096, 32000))])
    header = read_gguf_header(path)
    item = {
        "id": "m",
        "name": "Spill 8B Q4_K_M GGUF",
        "category": "open_weight_model",
        "gb": 12,
        "include": ["*.gguf"],
        "hardware": {
            "source": "gguf header",
            "quant": "Q4_K_M",
            "block_count": header["block_count"],
            "head_count": header["head_count"],
            "head_count_kv": header["head_count_kv"],
            "embedding_length": header["embedding_length"],
            "context_length": header["context_length"],
        },
    }
    row = advise_item(item, {}, ram_gb=32, vram_gb=8, free_gb=200)
    assert row["need_gb"] > 8
    assert row["gpu_fit"] == "too large"
    assert row["gpu_ram_fit"] in {"comfortable", "tight"}
    assert row["fit"] != "comfortable"
    gpu_only = advise_item(item, {}, ram_gb=32, vram_gb=24, free_gb=200)
    assert gpu_only["gpu_fit"] in {"comfortable", "tight"}
    assert gpu_only["fit"] == gpu_only["gpu_fit"]


def test_detect_nvidia_amd_and_apple_gpu_memory(tmp_path):
    def nvidia_run(argv):
        assert "nvidia-smi" in argv[0]
        return SimpleNamespace(returncode=0, stdout="24576\n")

    nvidia = detect_vram_gb(
        runner=nvidia_run,
        which=lambda name: "/usr/bin/nvidia-smi" if "nvidia-smi" in name else None,
        system="Linux",
        machine="x86_64",
    )
    assert nvidia == 24.0

    def amd_run(argv):
        if "rocm-smi" in argv[0]:
            return SimpleNamespace(returncode=0, stdout="GPU[0]\t\t: VRAM Total Memory (B): 17163091968\n")
        raise AssertionError(argv)

    amd = detect_vram_gb(
        runner=amd_run,
        which=lambda name: "/usr/bin/rocm-smi" if "rocm-smi" in name else None,
        system="Linux",
        machine="x86_64",
        sysfs_root=tmp_path / "missing-sysfs",
    )
    assert amd == round(17163091968 / 1024**3, 1)

    card = tmp_path / "drm" / "card0" / "device"
    card.mkdir(parents=True)
    (card / "mem_info_vram_total").write_text(str(8 * 1024**3), encoding="utf-8")
    sysfs = detect_vram_gb(
        runner=lambda argv: SimpleNamespace(returncode=1, stdout=""),
        which=lambda name: None,
        system="Linux",
        machine="x86_64",
        sysfs_root=tmp_path / "drm",
    )
    assert sysfs == 8.0

    apple = detect_vram_gb(
        runner=lambda argv: SimpleNamespace(returncode=0, stdout=str(16 * 1024**3)),
        which=lambda name: None,
        system="Darwin",
        machine="arm64",
        sysfs_root=tmp_path / "missing-sysfs",
    )
    assert apple == 16.0


def test_gguf_parameter_count_sums_tensor_sizes(tmp_path):
    path = tmp_path / "counted.gguf"
    # 50_000_000 + 30_000_000 = 80_000_000 parameters -> 0.08B
    _gguf(path, size_label="8B", tensors=[("a.weight", (5000, 10000)), ("b.weight", (3000, 10000))])
    header = read_gguf_header(path)
    assert header["params"] == 80_000_000
    folder = tmp_path / "01-llms" / "counted"
    folder.mkdir(parents=True)
    target = folder / "counted-Q4_K_M.gguf"
    target.write_bytes(path.read_bytes())
    found = scan_local({"category": "open_weight_model", "relpath": "01-llms/counted", "name": "Counted 8B"}, str(tmp_path))
    assert found["params_b"] == 0.08
    assert found["source"] == "gguf header"


def test_gguf_parameter_count_falls_back_to_size_label(tmp_path):
    folder = tmp_path / "01-llms" / "named"
    folder.mkdir(parents=True)
    _gguf(folder / "named-Q4_K_M.gguf", size_label="8B", tensors=[])
    found = scan_local({"category": "open_weight_model", "relpath": "01-llms/named", "name": "Named"}, str(tmp_path))
    assert found["params_b"] == 8.0
