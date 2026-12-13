"""Hand-downloaded installers are copied into the archive with a hash and never run."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.toolchain import CaptureError, capture, url_override_problem
from tests.conftest import AUTH, make_config

MANUAL = {"id": "s10-001", "method": "manual", "name": "CUDA"}
LAYOUT = {"id": "s10-006", "method": "manual", "name": "VS layout"}


@pytest.fixture
def no_subprocess(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("capture must not start a process")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(subprocess, "run", refuse)


def test_capture_copies_and_hashes_without_running(tmp_path, no_subprocess):
    exe = tmp_path / "downloads" / "cuda_13.5.0_windows.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"MZ fake installer")
    base = tmp_path / "archive"
    fields = capture(MANUAL, str(exe), str(base))
    dest = base / "10-glue" / "installers" / "s10-001" / exe.name
    assert dest.read_bytes() == b"MZ fake installer"
    assert fields["captured_sha256"] == hashlib.sha256(b"MZ fake installer").hexdigest()
    assert fields["captured_relpath"] == "10-glue/installers/s10-001/cuda_13.5.0_windows.exe"
    assert not list(dest.parent.glob("*.partial"))


def test_layout_folder_is_copied_with_sums(tmp_path, no_subprocess):
    layout = tmp_path / "vslayout"
    (layout / "packages").mkdir(parents=True)
    (layout / "vs_setup.exe").write_bytes(b"a")
    (layout / "packages" / "one.vsix").write_bytes(b"b")
    fields = capture(LAYOUT, str(layout), str(tmp_path / "archive"))
    dest = tmp_path / "archive" / "10-glue" / "installers" / "s10-006" / "vslayout"
    sums = (dest / "SHA256SUMS").read_text()
    assert "packages/one.vsix" in sums and fields["captured_files"] == 2


@pytest.mark.parametrize(
    ("item", "make"),
    [
        (MANUAL, lambda p: p.mkdir() or p),
        (LAYOUT, lambda p: p.write_bytes(b"x") or p),
    ],
)
def test_wrong_kind_is_rejected(tmp_path, item, make):
    target = make(tmp_path / "thing")
    with pytest.raises(CaptureError):
        capture(item, str(target), str(tmp_path / "archive"))


def test_traversal_relative_and_missing_paths_are_rejected(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b.exe").write_bytes(b"x")
    for bad in (str(tmp_path / "a" / ".." / "b.exe"), "b.exe", str(tmp_path / "nope.exe"), ""):
        with pytest.raises(CaptureError):
            capture(MANUAL, bad, str(tmp_path / "archive"))


def test_non_manual_items_are_refused(tmp_path):
    (tmp_path / "f").write_bytes(b"x")
    with pytest.raises(CaptureError):
        capture({"id": "s01-001", "method": "git"}, str(tmp_path / "f"), str(tmp_path))


def test_url_override_checks():
    assert url_override_problem("https://developer.download.nvidia.com/x.exe") is None
    assert url_override_problem("file:///etc/passwd")
    assert url_override_problem("-o/tmp/x")
    assert url_override_problem("https://a b")
    assert url_override_problem("") is None


def test_capture_route_and_import(tmp_path, clock, disk, no_subprocess):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk))
    exe = tmp_path / "LM-Studio-setup.exe"
    exe.write_bytes(b"installer")
    with TestClient(app, headers=AUTH) as client:
        result = client.post("/api/items/s09-020/capture", json={"path": str(exe)})
        assert result.status_code == 200, result.text
        rows = {row["id"]: row for row in client.get("/api/manual").json()["items"]}
        assert rows["s09-020"]["captured_sha256"] == hashlib.sha256(b"installer").hexdigest()
        assert client.post("/api/items/s01-001/capture", json={"path": str(exe)}).status_code in {400, 404}
        assert client.post("/api/items/s10-001/url-override", json={"url": "file:///x"}).status_code == 400
        assert client.post("/api/items/s10-001/url-override", json={"url": "https://example.com/c.exe"}).status_code == 200
        imported = client.post("/api/import", json={"items": {"s10-002": {"url_override": "-rf"}, "s10-003": {"url_override": "https://example.com/p.exe"}}})
        assert imported.status_code == 200
        items = app.state.state.snapshot()["items"]
        assert "url_override" not in (items.get("s10-002") or {})
        assert items["s10-003"]["url_override"] == "https://example.com/p.exe"


def test_catalog_keeps_five_manual_items():
    data = json.loads((Path(__file__).resolve().parents[1] / "data" / "catalog.json").read_text())
    assert sum(1 for item in data["items"] if item["method"] == "manual") == 5
