"""Feature: read SHA256SUMS-style files that a GitHub release publishes."""

from app.checksums import checksum_outcome, default_fetch, parse_sums, sums_candidates, upstream_files, verify_item
from tests.test_v4 import STUB_SHA, _http_item

BASE = "https://github.com/acme/tool/releases/download/v1/"


def _release(assets, files):
    calls = []

    def fetch(url, token=None):
        calls.append(url)
        if url.startswith("https://api.github.com/"):
            return {"assets": assets}
        return {"text": files[url]}

    return fetch, calls


def test_shared_sums_file_supplies_the_digest(tmp_path):
    assets = [
        {"name": "payload.bin", "size": 9, "browser_download_url": BASE + "payload.bin"},
        {"name": "SHA256SUMS", "browser_download_url": BASE + "SHA256SUMS"},
    ]
    fetch, calls = _release(assets, {BASE + "SHA256SUMS": f"{'0' * 64}  other.zip\n{STUB_SHA} *payload.bin\n"})
    rows = upstream_files(_http_item(), fetch)
    assert rows[0]["sha256"] == STUB_SHA and rows[0]["source"] == "github-sums"
    assert calls[-1] == BASE + "SHA256SUMS"


def test_file_specific_sha256_wins_and_digest_skips_the_download(tmp_path):
    assets = [
        {"name": "payload.bin", "browser_download_url": BASE + "payload.bin", "digest": "sha256:" + STUB_SHA},
        {"name": "payload.bin.sha256", "browser_download_url": BASE + "payload.bin.sha256"},
    ]
    fetch, calls = _release(assets, {})
    rows = upstream_files(_http_item(), fetch)
    assert rows[0]["source"] == "github" and len(calls) == 1
    assert [a["name"] for a in sums_candidates(assets + [{"name": "checksums.txt"}], "payload.bin")] == ["payload.bin.sha256", "checksums.txt"]


def test_sums_from_another_release_are_ignored(tmp_path):
    assets = [{"name": "SHA256SUMS", "browser_download_url": "https://evil.example/SHA256SUMS"}]
    fetch, calls = _release(assets, {})
    assert upstream_files(_http_item(), fetch)[0]["sha256"] == ""
    assert len(calls) == 1


def test_parse_formats():
    h = "c" * 64
    assert parse_sums(f"# comment\n{h}  build/payload.bin\n", "payload.bin") == h
    assert parse_sums(f"SHA256 (payload.bin) = {h}\n", "payload.bin") == h
    assert parse_sums(h + "\n", "payload.bin", single=True) == h
    assert parse_sums(h + "\n", "payload.bin") == ""
    assert parse_sums(f"{h}  payload.bin.old\n", "payload.bin") == ""


def test_mismatch_from_a_sums_file_is_caught(tmp_path):
    item = _http_item()
    target = tmp_path / item["relpath"]
    target.parent.mkdir(parents=True)
    target.write_bytes(b"not the stub")
    assets = [{"name": "sha256sums.txt", "browser_download_url": BASE + "sha256sums.txt"}]
    fetch, _ = _release(assets, {BASE + "sha256sums.txt": f"{STUB_SHA}  payload.bin\n"})
    report = verify_item(item, str(tmp_path), fetch, compute_local=True)
    assert checksum_outcome(report)["status"] == "mismatch"


def test_default_fetch_returns_text_for_plain_files(monkeypatch):
    class Response:
        headers = {}

        def read(self, size=-1):
            return b"abc  file\n"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr("app.checksums.urlopen", lambda request, timeout=30: Response())
    assert default_fetch(BASE + "SHA256SUMS") == {"text": "abc  file\n"}
