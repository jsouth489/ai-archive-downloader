"""Feature: download logs live on the archive, so a restart keeps the reason a transfer failed."""

from fastapi.testclient import TestClient

from app.hashing import _skipped
from app.logstore import LogStore, log_name
from app.main import create_app
from app.manifest import _files_for
from tests.conftest import AUTH, make_config

ITEM_ID = "s02-012"


def test_restart_reads_the_previous_error_line(tmp_path, clock, disk):
    first = create_app(make_config(tmp_path, clock=clock, disk=disk))
    first.state.queue.note(ITEM_ID, "curl: (22) The requested URL returned error: 503")
    assert (tmp_path / "nas" / ".logs" / "s02-012.log").is_file()
    second = create_app(make_config(tmp_path, clock=clock, disk=disk))
    client = TestClient(second, headers=AUTH)
    lines = client.get(f"/api/items/{ITEM_ID}/logs").json()["lines"]
    assert lines[-1] == "curl: (22) The requested URL returned error: 503"


def test_tokens_are_stored_as_stars(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk))
    app.state.queue.token_getter = lambda: "hf_SECRETvalue123"
    app.state.queue.note(ITEM_ID, "Authorization: Bearer hf_SECRETvalue123 was refused")
    text = (tmp_path / "nas" / ".logs" / "s02-012.log").read_text()
    assert "hf_SECRETvalue123" not in text and "Bearer *** was refused" in text
    assert "hf_SECRETvalue123" not in " ".join(app.state.queue.logs(ITEM_ID))


def test_rotation_keeps_one_older_generation(tmp_path):
    store = LogStore(lambda: str(tmp_path), max_bytes=50)
    for index in range(20):
        store.append("x/../evil", [f"line {index:02d} padding padding"])
    folder = tmp_path / ".logs"
    assert sorted(path.name for path in folder.iterdir()) == [log_name("x/../evil"), log_name("x/../evil") + ".1"]
    assert ".." not in log_name("x/../evil") and "/" not in log_name("x/../evil")
    assert store.tail("x/../evil")[-1] == "line 19 padding padding"


def test_logs_stay_out_of_hashes_and_the_manifest(tmp_path):
    folder = tmp_path / "02-coding" / "tool"
    (folder / ".logs").mkdir(parents=True)
    (folder / ".logs" / "a.log").write_text("x")
    (folder / "tool.bin").write_text("y")
    assert _skipped(tmp_path / ".logs" / "s02-012.log")
    rows = _files_for(tmp_path, "02-coding/tool")
    assert [row["path"] for row in rows] == ["02-coding/tool/tool.bin"]


def test_an_offline_archive_keeps_logs_in_memory(tmp_path, clock, disk):
    app = create_app(make_config(tmp_path, clock=clock, disk=disk))
    blocker = tmp_path / "nas" / ".logs"
    blocker.write_text("not a folder")
    app.state.queue.note(ITEM_ID, "first line")
    app.state.queue.note(ITEM_ID, "second line")
    lines = app.state.queue.logs(ITEM_ID)
    assert lines[0] == "first line" and "in memory only" in lines[1] and lines[-1] == "second line"
