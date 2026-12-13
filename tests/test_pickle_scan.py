"""Feature: a static scan of pickle-format weights, recorded after each download."""

import io
import os
import pickle
import zipfile
from collections import OrderedDict

from fastapi.testclient import TestClient

from app.main import create_app
from app.pickle_scan import classify, main, scan_file, scan_path, scan_stream, worst
from app.risk import item_risk, matches
from app.routes import proof
from tests.conftest import AUTH, make_config

EVIL_PROTO0 = b"cos\nsystem\n(S'echo pwned'\ntR."
TORCH_PKL = b"\x80\x02ctorch._utils\n_rebuild_tensor_v2\nq\x00(ctorch\nFloatStorage\nq\x01tq\x02Rq\x03."


class _Evil:
    """Pickling this only records a reference to os.system. Nothing runs."""

    def __reduce__(self):
        return (os.system, ("echo pwned",))


def test_benign_pickles_are_clean_for_every_protocol():
    for protocol in range(pickle.HIGHEST_PROTOCOL + 1):
        data = pickle.dumps(OrderedDict(a=[1, 2.5, "x"], b={1, 2}), protocol=protocol)
        result = scan_stream(io.BytesIO(data))
        assert result["verdict"] == "clean", (protocol, result)
        assert "collections.OrderedDict" in result["imports"]


def test_os_system_is_dangerous_for_global_and_stack_global():
    assert scan_stream(io.BytesIO(EVIL_PROTO0))["verdict"] == "dangerous"
    for protocol in range(2, pickle.HIGHEST_PROTOCOL + 1):
        result = scan_stream(io.BytesIO(pickle.dumps(_Evil(), protocol=protocol)))
        assert result["verdict"] == "dangerous"
        assert any(label.endswith(".system") for label in result["dangerous"])


def test_unknown_imports_are_suspicious_and_classify_rules():
    data = b"\x80\x02cmylib.models\nThing\nq\x00)Rq\x01."
    assert scan_stream(io.BytesIO(data))["verdict"] == "suspicious"
    assert classify("builtins", "eval") == "dangerous" and classify("__builtin__", "exec") == "dangerous"
    assert classify("torch._utils", "_rebuild_tensor_v2") == "safe" and classify("torch", "BFloat16Storage") == "safe"
    assert classify("subprocess", "Popen") == "dangerous" and classify("torch.hub", "load") == "dangerous"
    assert classify("numpy.core.multiarray", "_reconstruct") == "safe"


def test_large_byte_payloads_are_skipped_not_loaded():
    data = pickle.dumps({"blob": b"x" * (3 << 20)}, protocol=4)
    assert scan_stream(io.BytesIO(data))["verdict"] == "clean"


def test_not_a_pickle_and_worst_order():
    assert scan_stream(io.BytesIO(b"hello world, plain text"))["verdict"] == "not_pickle"
    assert scan_stream(io.BytesIO(b""))["verdict"] == "not_pickle"
    assert worst(["clean", "suspicious", "error"]) == "suspicious"
    assert worst(["clean", "dangerous"]) == "dangerous" and worst([]) == "none"


def test_torch_zip_and_legacy_formats(tmp_path):
    good = tmp_path / "pytorch_model.bin"
    with zipfile.ZipFile(good, "w") as archive:
        archive.writestr("archive/data.pkl", TORCH_PKL)
        archive.writestr("archive/data/0", b"\x00" * 64)
        archive.writestr("archive/version", "3\n")
    assert scan_file(good)["verdict"] == "clean"
    bad = tmp_path / "model.pt"
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("archive/data.pkl", pickle.dumps(_Evil(), protocol=2))
    assert scan_file(bad)["verdict"] == "dangerous"
    legacy = tmp_path / "legacy.ckpt"
    magic = pickle.dumps(0x1950A86A20F9469CFC6C, protocol=2)
    legacy.write_bytes(magic + pickle.dumps({"protocol_version": 1001}, protocol=2) + TORCH_PKL + pickle.dumps(["0"], protocol=2) + b"\x80raw tensor bytes")
    assert scan_file(legacy)["verdict"] == "clean"
    legacy_bad = tmp_path / "legacy-bad.ckpt"
    legacy_bad.write_bytes(magic + EVIL_PROTO0)
    assert scan_file(legacy_bad)["verdict"] == "dangerous"


def test_scan_path_skips_git_and_cli_exit_codes(tmp_path, capsys):
    folder = tmp_path / "repo"
    (folder / ".git").mkdir(parents=True)
    (folder / ".git" / "evil.pkl").write_bytes(EVIL_PROTO0)
    (folder / "weights.safetensors").write_bytes(b"{}")
    (folder / "opt.pt").write_bytes(pickle.dumps(OrderedDict(), protocol=2))
    result = scan_path(folder)
    assert result["verdict"] == "clean" and [row["path"] for row in result["files"]] == ["opt.pt"]
    assert main([str(folder)]) == 0
    (folder / "bad.pkl").write_bytes(EVIL_PROTO0)
    assert main([str(folder)]) == 1
    assert "dangerous" in capsys.readouterr().out


def test_risk_labels_follow_the_scan():
    item = {"method": "hf_snapshot", "license": "MIT"}
    clean = item_risk(item, {"local_formats": {"pickle": 1}, "pickle_scan": "clean"})
    assert "pickle" in clean["labels"] and "pickle_scanned_clean" in clean["labels"]
    assert matches(clean, "pickle_cleared") and not matches(clean, "safe_formats")
    bad = item_risk(item, {"local_formats": {"pickle": 1}, "pickle_scan": "dangerous", "pickle_scan_detail": "Dangerous"})
    assert "pickle_dangerous" in bad["labels"] and bad["pickle_scan_detail"] == "Dangerous"
    assert not matches(bad, "pickle_cleared")
    assert matches(item_risk(item, {"local_formats": {"safetensors": 1}}), "pickle_cleared")


def _custom(app, tmp_path, name="model.ckpt"):
    item = {
        "id": "custom-ckpt", "name": "Old checkpoint", "suite": 10, "tier": "opt", "kind": "web", "method": "http",
        "src": "https://example.com/" + name, "download_url": "https://example.com/" + name, "license": "MIT",
        "gb": 1, "size_bytes_est": 1, "note": "", "include": [], "exclude": [], "relpath": "10-glue/custom/" + name,
    }
    app.state.custom.add_item(item)
    target = tmp_path / "nas" / "10-glue" / "custom" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    return item, target


def test_queue_records_the_scan_and_alerts_on_danger(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk, settings={"desktop_notifications": False}))
    item, target = _custom(app, tmp_path)
    target.write_bytes(EVIL_PROTO0)
    queue = app.state.queue
    events = []
    queue.notifications = type("Recorder", (), {"dispatch": lambda self, settings, event, detail: events.append(event)})()
    queue._record_pickle_scan(item["id"], item, queue._scan_pickles(item, {"pickle": 1}))
    record = app.state.state.snapshot()["items"][item["id"]]
    assert record["pickle_scan"] == "dangerous" and "os.system" in record["pickle_scan_detail"]
    assert events == ["pickle_dangerous"]
    assert any("Pickle scan" in line for line in queue.logs(item["id"]))
    assert queue._scan_pickles(item, {"safetensors": 2}) is None
    app.state.state.data["settings"]["scan_pickles"] = False
    assert queue._scan_pickles(item, {"pickle": 1}) is None


def test_scan_routes(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk))
    proof.register(app)
    item, target = _custom(app, tmp_path, "model.pt")
    target.write_bytes(pickle.dumps(OrderedDict(w=1), protocol=2))
    client = TestClient(app, headers=AUTH)
    scanned = client.post(f"/api/items/{item['id']}/scan").json()
    assert scanned["verdict"] == "clean" and scanned["files"][0]["path"].endswith("model.pt")
    assert app.state.state.snapshot()["items"][item["id"]]["pickle_scan"] == "clean"
    summary = client.get("/api/pickle-scan").json()
    assert summary["counts"].get("clean") == 1 and summary["verdict"] == "clean"
    assert client.post("/api/items/nope/scan").status_code == 404
    row = next(row for row in client.get("/api/items").json()["items"] if row["id"] == item["id"])
    assert "pickle_scanned_clean" in row["risk"]["labels"]
