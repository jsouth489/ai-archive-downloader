"""Fixes from the phase 6 review, one focused test each."""

import pytest
from fastapi.testclient import TestClient

from app.security import is_proxied, should_inject_token
from tests.conftest import AUTH, TEST_TOKEN
from tests.test_team import LOCAL, _app, _enable


class _Team:
    enabled = True

    def is_trusted_client(self, host):
        return host == "127.0.0.1"


def test_proxy_headers_mean_the_caller_is_not_local():
    assert is_proxied({"x-forwarded-for": "203.0.113.4"})
    assert is_proxied({"forwarded": "for=203.0.113.4"})
    assert not is_proxied({"host": "127.0.0.1"})
    assert should_inject_token(_Team(), "127.0.0.1", {})
    assert not should_inject_token(_Team(), "127.0.0.1", {"x-forwarded-for": "203.0.113.4"})


def test_launch_token_is_refused_through_a_reverse_proxy(tmp_path):
    app = _app(tmp_path)
    _enable(app)
    proxied = {**AUTH, "X-Forwarded-For": "203.0.113.4"}
    with TestClient(app, client=LOCAL) as client:
        assert client.get("/api/items", headers=AUTH).status_code == 200
        assert client.get("/api/items", headers=proxied).status_code == 403
        page = client.get("/", headers={"X-Forwarded-For": "203.0.113.4"})
        assert TEST_TOKEN not in page.text
        assert TEST_TOKEN in client.get("/").text


# Pickle scanner evasions. Each byte string below is only read by the scanner, never loaded.

def _scan(data: bytes) -> str:
    import io

    from app.pickle_scan import scan_stream

    return scan_stream(io.BytesIO(data))["verdict"]


def test_stack_global_is_judged_on_the_real_top_of_the_stack():
    # Push os, system, then two safe looking strings and POP them: the Unpickler
    # imports os.system, an older scan saw collections.OrderedDict and said clean.
    # The scan cannot name the import any more, so it is not cleared.
    data = (
        b"\x80\x04\x8c\x02os\x94\x8c\x06system\x94\x8c\x0bcollections\x8c\x0bOrderedDict0"
        b"0\x93\x8c\x02ls\x85R."
    )
    assert _scan(data) == "suspicious"
    # Module and name come back from the memo.
    memo = b"\x80\x04\x8c\x02os\x94\x8c\x06system\x94N0h\x00h\x01\x93."
    assert _scan(memo) == "dangerous"


def test_protocol_0_lines_the_unpickler_accepts_do_not_stop_the_scan():
    # INT 0x10 is fine for the Unpickler, and so is a STRING with a byte that is not ASCII.
    assert _scan(b"I0x10\n0cos\nsystem\n(S'ls'\ntR.") == "dangerous"
    assert _scan(b"S'\xc3\xa9'\n0cos\nsystem\n(S'ls'\ntR.") == "dangerous"
    assert _scan(b"cos \nsystem\n(S'ls'\ntR.") == "dangerous"


def test_dotted_names_and_the_extension_registry_are_not_cleared():
    from app.pickle_scan import classify

    assert classify("posixpath", "os.system") == "dangerous"
    assert classify("torch._utils", "_rebuild_tensor.__globals__") == "unknown"
    assert classify("torch", "serialization.FloatStorage") == "unknown"
    assert _scan(b"\x80\x02\x82\x01)R.") == "suspicious"


def test_a_zip_inside_a_zip_is_scanned(tmp_path):
    import io
    import zipfile

    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("archive/data.pkl", b"cos\nsystem\n(S'ls'\ntR.")
    outer = tmp_path / "model.pt"
    with zipfile.ZipFile(outer, "w") as z:
        z.writestr("archive/data.pkl", b"\x80\x02}q\x00.")
        z.writestr("extra/weights.zip", inner.getvalue())
    from app.pickle_scan import scan_file

    result = scan_file(outer)
    assert result["verdict"] == "dangerous", result


def test_restore_refuses_a_mirror_manifest_this_computer_did_not_sign(tmp_path):
    import json

    import pytest

    from app.restore import RestoreError, restore
    from tests.test_restore import _mirrored

    data, base, mirror = _mirrored(tmp_path)
    (base / "ARCHIVE-MANIFEST.json").unlink()
    (base / "02/b.txt").unlink()
    # The good case: the mirror's manifest is signed by this computer's key.
    assert restore(str(base), str(mirror), data_dir=data)["restored"] == 1
    # Someone rewrites the mirror's manifest so it would replace an archive file.
    (base / "ARCHIVE-MANIFEST.json").unlink()
    manifest = json.loads((mirror / "ARCHIVE-MANIFEST.json").read_text())
    manifest["items"][0]["files"][0]["sha256"] = "0" * 64
    (mirror / "ARCHIVE-MANIFEST.json").write_text(json.dumps(manifest))
    with pytest.raises(RestoreError, match="not signed by this computer"):
        restore(str(base), str(mirror), data_dir=data)
    assert (base / "01/m/a.bin").read_bytes() == b"alpha"


def test_a_job_that_raises_any_error_is_marked_failed():
    from app.dedupe import BackgroundJob

    job = BackgroundJob()

    def work():
        raise AttributeError("bad index entry")

    job._launch({"mode": "x"}, work, background=False)
    assert job.status()["status"] == "failed" and "bad index" in job.status()["message"]


def test_ollama_refuses_a_path_that_would_add_modelfile_lines(tmp_path):
    import sys

    import pytest

    if sys.platform == "win32":
        pytest.skip("Windows folder names cannot hold a line break")

    from app.runtimes import HandoffError
    from tests.test_runtimes import ITEM, _fill, _runtimes

    base = tmp_path / "evil\nSYSTEM hi"
    _fill(base)
    runner_calls = []
    runtimes = _runtimes(tmp_path, base, runner=lambda argv, timeout=1800: runner_calls.append(argv) or (0, "", ""))
    with pytest.raises(HandoffError, match="line break"):
        runtimes.handoff(ITEM, "model-Q4_K_M.gguf", "ollama")
    assert runner_calls == []


def test_drive_builder_refuses_an_unsigned_manifest(tmp_path):
    import pytest

    from app.drive_builder import DriveError, DriveJob
    from tests.test_drive_builder import _archive

    app, base, items, records = _archive(tmp_path)
    from app.signing import SIG_NAME

    (base / SIG_NAME).unlink(missing_ok=True)
    with pytest.raises(DriveError, match="not signed"):
        DriveJob(app.state.config.data_dir).start(str(base), str(tmp_path / "drive"), items, records, background=False)


def test_search_index_skips_markdown_links_that_point_outside(tmp_path):
    from app.search_index import SearchIndex

    secret = tmp_path / "secret.md"
    secret.write_text("hunter2 private notes")
    base = tmp_path / "archive"
    folder = base / "01-llms" / "m"
    folder.mkdir(parents=True)
    (folder / "README.md").symlink_to(secret)
    (folder / "CARD.md").write_text("tensor friendly model card")
    index = SearchIndex(tmp_path / "data")
    index.build([{"id": "x", "name": "M", "relpath": "01-llms/m"}], {}, str(base))
    assert index.search("hunter2")["results"] == []
    assert index.search("friendly")["results"]


def test_offline_checks_with_a_trusted_key_do_not_pass_on_the_archive_copy(tmp_path):
    from app import aibom, attest, signing
    from tests.test_restore import _archive

    base = tmp_path / "archive"
    _archive(base, {"01/a.bin": b"alpha"})
    mine, theirs = tmp_path / "mine", tmp_path / "theirs"
    signing.ensure_key(mine)
    # Someone re-signs everything with their own key and leaves their public key in the archive.
    signing.sign_archive(str(base), theirs)
    items = [{"id": "x", "name": "X", "relpath": "01", "method": "direct"}]
    records = {"x": {"status": "completed"}}
    aibom.export_bom(str(base), items, records, theirs)
    attest.export_attestations(str(base), items, records, theirs)
    assert signing.main([str(base)]) == 0  # no trusted key named: the archive's own key is reported
    assert signing.main([str(base), str(mine)]) == 1
    assert aibom.main(["verify", str(base), str(mine)]) == 1
    assert attest.main(["verify", str(base), str(mine), "--no-files"]) == 1
    pem = (mine / "signing" / signing.PUB_NAME).read_bytes()
    assert attest.verify_attestations(str(base), None, pem)["status"] == "invalid"
    assert aibom.verify_bom(str(base), None, pem)["status"] == "invalid"
    assert signing.main([str(base), str(tmp_path / "nope")]) == 2


def test_catalog_feed_never_follows_a_redirect_to_another_host():
    import io
    import urllib.request

    import pytest

    from app.catalog_feed import FeedError, _SameSiteRedirects

    handler = _SameSiteRedirects()
    request = urllib.request.Request("https://feed.example/catalog.json", headers={"Authorization": "Bearer secret"})
    for target in ("https://elsewhere.example/c.json", "http://feed.example/c.json"):
        with pytest.raises(FeedError, match="redirected"):
            handler.redirect_request(request, io.BytesIO(), 302, "Found", {}, target)
    same = handler.redirect_request(request, io.BytesIO(), 302, "Found", {}, "https://feed.example/v2/catalog.json")
    assert same.full_url == "https://feed.example/v2/catalog.json"


def test_viewers_do_not_see_the_webhook_address(tmp_path):
    from tests.test_team import _signed_in

    app = _app(tmp_path)
    app.state.queue.update_settings({"webhook_url": "https://hooks.example/secret-path"})
    _enable(app)
    viewer = _signed_in(app, "vic")
    assert "secret-path" not in viewer.get("/api/snapshot").text
    with TestClient(app, headers=AUTH, client=LOCAL) as owner:
        assert owner.get("/api/snapshot").json()["settings"]["webhook_url"].endswith("secret-path")


def test_cli_warns_on_network_bind_without_team_mode(tmp_path):
    from app.cli import CliError, check_host, network_warning

    with pytest.raises(CliError):
        check_host("0.0.0.0", allow_network=False, env={})  # noqa: S104
    assert check_host("0.0.0.0", allow_network=True, env={}) == "0.0.0.0"  # noqa: S104
    assert network_warning("127.0.0.1", tmp_path) is None
    warning = network_warning("0.0.0.0", tmp_path)  # noqa: S104
    assert warning and "team mode" in warning
    data = tmp_path / "team.json"
    data.write_text('{"enabled": true, "users": {"a": {}}}', encoding="utf-8")
    assert network_warning("0.0.0.0", tmp_path) is None  # noqa: S104


def test_cli_mcp_leaves_catalog_choice_to_the_server(tmp_path, monkeypatch):
    import argparse

    import app.mcp_server as mcp
    from app import cli

    seen = {}
    monkeypatch.setattr(mcp, "main", lambda argv: seen.setdefault("argv", argv) and 0)
    cli.run_mcp(argparse.Namespace(data_dir=str(tmp_path), catalog=None, archive=None))
    assert "--catalog" not in seen["argv"]


def test_import_keeps_setting_types_and_checks_the_policy(client, app):
    client.post("/api/import", json={"settings": {"scan_pickles": "false", "max_retries": "9", "min_free_gb": 30}})
    settings = app.state.state.settings()
    assert settings["scan_pickles"] is True and settings["max_retries"] == 5 and settings["min_free_gb"] == 30
    bad = client.post("/api/import", json={"settings": {"policy": "block everything"}})
    assert bad.status_code == 400
