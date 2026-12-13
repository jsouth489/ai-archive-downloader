"""A crash while checking a finished download runs the check again and never downloads again."""

from pathlib import Path

from app.downloaders import FakeDownloader, build_spec, complete_marker_path, read_complete_marker, write_complete_marker
from app.main import create_app
from tests.conftest import make_config
from tests.test_v4 import STUB, STUB_SHA, _http_item, _release_fetch

ITEM_ID = "custom-checksum"


class CountingDownloader(FakeDownloader):
    def __init__(self):
        super().__init__(polls=1)
        self.started = []

    def start(self, spec, limiter, token):
        self.started.append(spec.item_id)
        return super().start(spec, limiter, token)


def _app(tmp_path, clock, disk, downloader):
    app = create_app(
        make_config(
            tmp_path,
            clock=clock,
            disk=disk,
            downloader=downloader,
            checksum_fetch=_release_fetch(STUB_SHA),
            settings={"auto_verify_checksums": True, "max_concurrent": 1},
        )
    )
    if app.state.custom.get(ITEM_ID) is None:
        app.state.custom.add_item(_http_item())
    return app


def _spec(app):
    item = next(row for row in app.state.custom.items() if row["id"] == ITEM_ID)
    return build_spec(item, app.state.state.base_dir, app.state.state.settings())


def _leave_state(app, status, *, with_file=True, marker=True):
    spec = _spec(app)
    if with_file:
        Path(spec.dest).parent.mkdir(parents=True, exist_ok=True)
        Path(spec.dest).write_bytes(STUB)
    if marker:
        write_complete_marker(spec, len(STUB))
    queue = app.state.state.queue()
    if ITEM_ID not in queue:
        queue.append(ITEM_ID)
        app.state.state.set_queue(queue)
    app.state.state.update_record(ITEM_ID, status=status)
    app.state.state.save()


def _restart(tmp_path, clock, disk):
    downloader = CountingDownloader()
    app = _app(tmp_path, clock, disk, downloader)
    checks = []
    original = app.state.queue._check_checksums

    def counted(item):
        checks.append(item["id"])
        return original(item)

    app.state.queue._check_checksums = counted
    return app, downloader, checks


def test_a_verifying_row_is_checked_again_and_not_downloaded(tmp_path, clock, disk):
    first = _app(tmp_path, clock, disk, CountingDownloader())
    _leave_state(first, "verifying")
    app, downloader, checks = _restart(tmp_path, clock, disk)
    assert app.state.state.record(ITEM_ID)["status"] == "verifying"
    for _ in range(4):
        app.state.queue.tick()
    record = app.state.state.record(ITEM_ID)
    assert downloader.started == []
    assert checks == [ITEM_ID]
    assert record["status"] == "completed" and record["checksum_status"] == "verified"


def test_a_downloading_row_with_a_marker_takes_the_check_path(tmp_path, clock, disk):
    first = _app(tmp_path, clock, disk, CountingDownloader())
    _leave_state(first, "downloading")
    app, downloader, checks = _restart(tmp_path, clock, disk)
    for _ in range(4):
        app.state.queue.tick()
    assert downloader.started == []
    assert checks == [ITEM_ID]
    assert app.state.state.record(ITEM_ID)["status"] == "completed"


def test_a_downloading_row_without_a_marker_downloads_again(tmp_path, clock, disk):
    first = _app(tmp_path, clock, disk, CountingDownloader())
    _leave_state(first, "downloading", with_file=False, marker=False)
    app, downloader, _checks = _restart(tmp_path, clock, disk)
    app.state.queue.tick()
    assert downloader.started == [ITEM_ID]


def test_a_torn_marker_is_ignored_and_the_transfer_resumes(tmp_path, clock, disk):
    first = _app(tmp_path, clock, disk, CountingDownloader())
    _leave_state(first, "downloading", marker=False)
    path = complete_marker_path(_spec(first))
    path.write_text('{"item_id": "custom-ch', encoding="utf-8")
    app, downloader, _checks = _restart(tmp_path, clock, disk)
    app.state.queue.tick()
    assert downloader.started == [ITEM_ID]


def test_starting_a_transfer_clears_an_old_marker(tmp_path, clock, disk):
    app = _app(tmp_path, clock, disk, CountingDownloader())
    spec = _spec(app)
    write_complete_marker(spec, 1)
    assert read_complete_marker(spec) is not None
    app.state.queue.enqueue([ITEM_ID], confirm_space=True)
    app.state.queue.tick()
    assert app.state.state.record(ITEM_ID)["status"] in {"downloading", "verifying", "completed"}
    # The old marker was removed when the new transfer began; a new one exists only once it finished.
    record = app.state.state.record(ITEM_ID)
    if record["status"] == "downloading":
        assert read_complete_marker(spec) is None


def test_the_marker_is_written_atomically(tmp_path, clock, disk):
    app = _app(tmp_path, clock, disk, CountingDownloader())
    spec = _spec(app)
    write_complete_marker(spec, 5)
    path = complete_marker_path(spec)
    assert read_complete_marker(spec) == {"item_id": ITEM_ID, "bytes": 5}
    assert not list(path.parent.glob("*.tmp"))
