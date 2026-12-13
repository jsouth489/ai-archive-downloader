"""Feature: risk labels for pickle files, gated access and license terms."""

from fastapi.testclient import TestClient

from app.catalog import queue_warnings
from app.main import create_app
from app.risk import format_of, item_risk, license_kind, matches, predicted_formats, scan_formats
from tests.conftest import AUTH, make_config


def test_formats_and_licenses():
    assert format_of("model.safetensors") == "safetensors" and format_of("pytorch_model.BIN") == "pickle"
    assert format_of("x.gguf") == "gguf" and format_of("README.md") == "other"
    assert license_kind("Apache 2.0") == "open" and license_kind("MIT") == "open"
    assert license_kind("CC BY-NC 4.0 (non-commercial)") == "restricted"
    assert license_kind("Custom (MIT-style grant plus conditions)") == "custom"
    assert license_kind("NVIDIA EULA") == "custom" and license_kind("") == "unknown"


def test_prediction_from_catalog_patterns():
    assert predicted_formats({"method": "hf_files", "include": ["*.safetensors", "*.json"]}) == {"safetensors", "other"}
    assert predicted_formats({"method": "hf_files", "include": ["*Q4_K_M*"]}) is None
    assert predicted_formats({"method": "hf_snapshot", "include": []}) is None
    assert predicted_formats({"method": "http", "download_url": "https://x.example/a/model.ckpt?dl=1"}) == {"pickle"}
    assert predicted_formats({"method": "git"}) == set()


def test_local_scan_wins_over_the_catalog(tmp_path):
    (tmp_path / "m" / ".git").mkdir(parents=True)
    (tmp_path / "m" / "model.safetensors").write_bytes(b"x")
    (tmp_path / "m" / "training_args.bin").write_bytes(b"x")
    (tmp_path / "m" / ".git" / "hidden.pt").write_bytes(b"x")
    counts = scan_formats(tmp_path / "m")
    assert counts == {"safetensors": 1, "pickle": 1}
    risk = item_risk({"method": "hf_snapshot", "license": "MIT", "gated": True}, {"local_formats": counts})
    assert risk["pickle"] is True and risk["source"] == "local"
    assert matches(risk, "pickle") and matches(risk, "gated") and not matches(risk, "safe_formats")
    assert scan_formats(tmp_path / "missing") is None


def test_items_carry_risk_and_filter_by_it(tmp_path, clock, disk):
    client = TestClient(create_app(make_config(tmp_path, clock=clock, disk=disk)), headers=AUTH)
    rows = client.get("/api/items").json()["items"]
    assert all("risk" in row for row in rows)
    gated = client.get("/api/items", params={"risk": "gated"}).json()["items"]
    assert gated and all(row["gated"] for row in gated)
    custom = client.get("/api/items", params={"risk": "license_custom"}).json()["items"]
    assert custom and all(row["risk"]["license_kind"] == "custom" for row in custom)


def test_queue_warns_about_pickle_files(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk))
    item = {
        "id": "custom-ckpt", "name": "Old checkpoint", "suite": 10, "tier": "opt", "kind": "web", "method": "http",
        "src": "https://example.com/model.ckpt", "download_url": "https://example.com/model.ckpt", "license": "MIT",
        "gb": 1, "size_bytes_est": 1, "note": "", "include": [], "exclude": [], "relpath": "10-glue/custom/model.ckpt",
    }
    app.state.custom.add_item(item)
    warnings = queue_warnings(app.state.catalog, app.state.custom.items(), ["custom-ckpt"], {})
    assert any("pickle" in text and "Old checkpoint" in text for text in warnings)


def test_download_records_local_formats(tmp_path, clock, disk):
    from tests.test_v4 import STUB_SHA, _http_item, _release_fetch

    app = create_app(make_config(tmp_path, clock=clock, disk=disk, fake_polls=1, checksum_fetch=_release_fetch(STUB_SHA)))
    app.state.custom.add_item(_http_item())
    queue = app.state.queue
    queue.enqueue(["custom-checksum"], confirm_space=True)
    for _ in range(10):
        queue.tick()
    record = queue.state.record("custom-checksum")
    assert record["status"] == "completed"
    assert record["local_formats"] == {"pickle": 1}
