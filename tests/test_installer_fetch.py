"""Manual installers with a fixed vendor link download straight into 10-glue/installers."""

import hashlib
import io
import threading

import pytest
from fastapi.testclient import TestClient

from app.installer_fetch import KNOWN_LINKS, InstallerFetchError, check_item, fetch_one
from app.main import create_app
from tests.conftest import AUTH, make_config


class FakeResponse(io.BytesIO):
    def __init__(self, body, url, headers=None):
        super().__init__(body)
        self._url = url
        self.headers = headers if headers is not None else {"Content-Length": str(len(body))}

    def geturl(self):
        return self._url


def opener_for(files):
    calls = []

    def opener(request, timeout=60):
        calls.append(request.full_url)
        body, final, headers = files[request.full_url]
        return FakeResponse(body, final, headers)

    opener.calls = calls
    return opener


PY = KNOWN_LINKS["s10-003"]


def test_only_manual_rows_with_a_fixed_https_link_are_fetched():
    with pytest.raises(InstallerFetchError, match="queue downloads"):
        check_item({"id": "x", "method": "http"}, {})
    with pytest.raises(InstallerFetchError, match="NVIDIA https download link"):
        check_item({"id": "s10-002", "method": "manual"}, {})
    with pytest.raises(InstallerFetchError, match="layout command"):
        check_item({"id": "s10-006", "method": "manual"}, {})
    with pytest.raises(InstallerFetchError, match="https only"):
        check_item({"id": "s10-002", "method": "manual"}, {"url_override": "http://example.com/driver.exe"})
    with pytest.raises(InstallerFetchError, match="NVIDIA"):
        check_item({"id": "s10-002", "method": "manual"}, {"url_override": "https://example.com/driver.exe"})
    nvidia = "https://us.download.nvidia.com/Windows/566.36/566.36-desktop-win10-win11-64bit-international-dch-whql.exe"
    assert check_item({"id": "s10-002", "method": "manual"}, {"url_override": nvidia}) == [nvidia]
    assert check_item({"id": "s10-003", "method": "manual"}, {}) == PY


def test_a_short_download_is_not_kept(tmp_path):
    opener = opener_for({"https://example.com/a.exe": (b"abc", "https://example.com/a.exe", {"Content-Length": "10"})})
    with pytest.raises(InstallerFetchError, match="stopped early"):
        fetch_one("https://example.com/a.exe", tmp_path, threading.Event(), opener=opener)
    assert list(tmp_path.iterdir()) == []


def test_unsafe_names_and_plain_http_redirects_are_refused(tmp_path):
    opener = opener_for({
        "https://example.com/a": (b"abc", "https://example.com/a", {"Content-Disposition": 'attachment; filename="../../evil.exe"'}),
        "https://example.com/b": (b"abc", "http://example.com/b.exe", {}),
    })
    name, _, _ = fetch_one("https://example.com/a", tmp_path, threading.Event(), opener=opener)
    assert name == "evil.exe" and (tmp_path / "evil.exe").exists()
    with pytest.raises(InstallerFetchError, match="plain http"):
        fetch_one("https://example.com/b", tmp_path, threading.Event(), opener=opener)


def test_route_saves_both_python_installers_with_hashes(tmp_path):
    app = create_app(make_config(tmp_path))
    files = {
        PY[0]: (b"three-fourteen", PY[0], None),
        PY[1]: (b"three-fifteen", PY[1], None),
    }
    files = {url: (body, final, {"Content-Length": str(len(body))}) for url, (body, final, _) in files.items()}
    app.state.installer_opener = opener_for(files)
    client = TestClient(app, headers=AUTH)
    row = next(item for item in client.get("/api/manual").json()["items"] if item["id"] == "s10-003")
    assert row["fetch_links"] == PY
    started = client.post("/api/items/s10-003/fetch-installer")
    assert started.status_code == 200
    app.state.installer_fetch.wait(10)
    job = client.get("/api/installers/fetch/status").json()
    assert job["status"] == "done", job
    folder = tmp_path / "nas" / "10-glue" / "installers" / "s10-003"
    assert (folder / "python-3.14.11-amd64.exe").read_bytes() == b"three-fourteen"
    sums = (folder / "SHA256SUMS").read_text()
    assert hashlib.sha256(b"three-fifteen").hexdigest() + "  python-3.15.3-amd64.exe" in sums
    record = app.state.state.record("s10-003")
    assert record["captured_files"] == 2 and record["captured_relpath"] == "10-glue/installers/s10-003"
    assert record["installer_sources"] == PY
    assert not app.state.state.snapshot()["manual_checks"].get("s10-003")


def test_lm_studio_takes_the_name_from_the_redirect(tmp_path):
    app = create_app(make_config(tmp_path))
    link = KNOWN_LINKS["s09-020"][0]
    final = "https://installers.lmstudio.ai/win32/x64/0.4.31-1/LM-Studio-0.4.31-1-x64.exe"
    app.state.installer_opener = opener_for({link: (b"lm", final, {"Content-Length": "2"})})
    client = TestClient(app, headers=AUTH)
    assert client.post("/api/items/s09-020/fetch-installer").status_code == 200
    app.state.installer_fetch.wait(10)
    record = app.state.state.record("s09-020")
    assert record["captured_relpath"] == "10-glue/installers/s09-020/LM-Studio-0.4.31-1-x64.exe"
    assert record["captured_sha256"] == hashlib.sha256(b"lm").hexdigest()


def test_no_link_is_a_clear_400(tmp_path):
    client = TestClient(create_app(make_config(tmp_path)), headers=AUTH)
    response = client.post("/api/items/s10-001/fetch-installer")
    assert response.status_code == 400 and "NVIDIA https download link" in response.json()["detail"]
