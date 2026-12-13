"""Phase 3: smaller correctness fixes."""

from pathlib import Path

from app.catalog import queue_warnings
from app.checksums import checksum_outcome, upstream_files
from app.hashing import generate_sums
from app.util import is_transient_error


def test_unknown_errors_are_not_retried():
    assert is_transient_error("Connection reset by peer") is True
    assert is_transient_error("HTTP 503 Service Unavailable") is True
    assert is_transient_error("404 Repository Not Found") is False
    assert is_transient_error("No space left on device") is False
    assert is_transient_error("something odd happened") is False


def test_no_upstream_digest_reads_as_unverified():
    outcome = checksum_outcome({"files": [{"status": "local_only"}]})
    assert outcome["ok"] is True
    assert outcome["status"] == "unverified"


def test_kiwix_zim_uses_its_sha256_file():
    digest = "ab" * 32
    urls = []

    def fetch(url, token=None):
        urls.append(url)
        return {"text": f"{digest}  wikipedia_en_all_maxi_2026-08.zim\n"}

    item = {
        "method": "http",
        "src": "https://download.kiwix.org/zim/wikipedia/wikipedia_en_all_maxi_2026-08.zim",
        "download_url": "https://download.kiwix.org/zim/wikipedia/wikipedia_en_all_maxi_2026-08.zim",
        "relpath": "10-glue/kiwix/wikipedia_en_all_maxi_2026-08.zim",
    }
    rows = upstream_files(item, fetch)
    assert urls == [item["download_url"] + ".sha256"]
    assert rows[0]["sha256"] == digest
    assert rows[0]["source"] == "kiwix"


def test_hash_index_stays_inside_the_archive(tmp_path):
    root = tmp_path / "archive"
    deep = root / "01-llms" / "model"
    deep.mkdir(parents=True)
    (deep / "a.bin").write_bytes(b"x")
    result = generate_sums(deep, root)
    assert Path(result["index"]) == root / "SHA256SUMS-INDEX.txt"
    outside = generate_sums(root, root)
    assert Path(outside["index"]).parent == root
    assert not (tmp_path / "SHA256SUMS-INDEX.txt").exists()


def test_plain_http_items_get_a_warning(app):
    item = {
        "id": "custom-plain",
        "name": "Plain mirror",
        "suite": 10,
        "method": "http",
        "src": "http://mirror.example/file.bin",
        "download_url": "http://mirror.example/file.bin",
        "custom": True,
    }
    warnings = queue_warnings(app.state.catalog, [item], ["custom-plain"], {})
    assert any("Plain http" in line and "Plain mirror" in line for line in warnings)


def test_xet_listing_still_yields_sha256():
    """Xet-backed repos list an lfs sha256 next to the xetHash; the check must keep using it."""
    sha = "cd" * 32

    def fetch(url, token=None):
        return [{"type": "file", "path": "model.safetensors", "size": 10, "xetHash": "ef" * 32, "lfs": {"oid": sha, "sha256": sha, "size": 10}}]

    rows = upstream_files({"method": "hf_snapshot", "src": "org/model"}, fetch)
    assert rows[0]["sha256"] == sha
