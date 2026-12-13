"""P2-8: PAR2 repair files, tested with a stand-in for the par2 tool."""

import base64
import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.hashing import generate_sums, verify_sums
from app.main import create_app
from app.manifest import _files_for
from app.parity import INDEX_NAME, PARITY_DIR, Parity, ParityError, _chunks
from tests.conftest import AUTH, make_config


class FakePar2:
    """Stores whole copies in the .par2 file, enough to prove the flow around par2."""

    def __init__(self, repair_works: bool = True):
        self.calls: list[list[str]] = []
        self.repair_works = repair_works

    def __call__(self, argv: list[str], cwd: str) -> tuple[int, str, str]:
        self.calls.append(argv)
        folder = Path(cwd)
        rest = argv[argv.index("-q") + 1 :]
        target = folder / rest[0]
        members = rest[2:] if len(rest) > 1 and rest[1] == "--" else []
        if argv[1] == "create":
            payload = {name: base64.b64encode((folder / name).read_bytes()).decode() for name in members}
            target.write_text(json.dumps(payload), encoding="utf-8")
            target.with_name(target.stem + ".vol00+01.par2").write_text("volume", encoding="utf-8")
            return 0, "", ""
        if argv[1] == "repair":
            if not self.repair_works:
                (folder / json.loads(target.read_text(encoding="utf-8")).popitem()[0]).write_bytes(b"still wrong")
                return 1, "", "Repair is not possible."
            for name, data in json.loads(target.read_text(encoding="utf-8")).items():
                path = folder / name
                if not path.exists() or path.read_bytes() != base64.b64decode(data):
                    path.write_bytes(base64.b64decode(data))
            return 0, "", ""
        return 2, "", "unknown"


def _suite(base: Path) -> Path:
    folder = base / "01-llms"
    (folder / "model").mkdir(parents=True)
    (folder / "model" / "weights.gguf").write_bytes(b"original weights " * 100)
    (folder / "model" / "config.json").write_text('{"a": 1}', encoding="utf-8")
    return folder


def _parity(base: Path, runner, percent: int = 5, busy=lambda: False, which=lambda name: "/usr/bin/par2") -> Parity:
    return Parity(lambda: str(base), lambda: percent, busy=busy, runner=runner, which=which)


def test_build_and_repair_restores_the_original_hash(tmp_path):
    folder = _suite(tmp_path)
    runner = FakePar2()
    parity = _parity(tmp_path, runner)
    result = parity.build("01-llms")
    assert result["built"] == 1 and result["sets"] == 1
    assert (folder / PARITY_DIR / "set-0000.par2").exists()
    assert not (folder / PARITY_DIR / ".building").exists()
    index = json.loads((folder / PARITY_DIR / INDEX_NAME).read_text(encoding="utf-8"))
    assert {row["path"] for row in index["sets"]["set-0000"]["files"]} == {"model/config.json", "model/weights.gguf"}
    assert runner.calls[0][:6] == ["/usr/bin/par2", "create", "-r5", "-B", ".", "-q"]

    weights = folder / "model" / "weights.gguf"
    good = hashlib.sha256(weights.read_bytes()).hexdigest()
    weights.write_bytes(b"bit rot")
    repaired = parity.repair("01-llms/model/weights.gguf")
    assert repaired["repaired"] is True
    assert hashlib.sha256(weights.read_bytes()).hexdigest() == good
    assert not (folder / "model" / "weights.gguf.damaged").exists()
    repair_call = runner.calls[-1]
    assert repair_call[1] == "repair" and repair_call[-1] == "model/weights.gguf.damaged"


def test_failed_repair_puts_the_original_bytes_back(tmp_path):
    folder = _suite(tmp_path)
    _parity(tmp_path, FakePar2()).build("01-llms")
    weights = folder / "model" / "weights.gguf"
    weights.write_bytes(b"bit rot")
    result = _parity(tmp_path, FakePar2(repair_works=False)).repair("01-llms/model/weights.gguf")
    assert result["repaired"] is False and result["ok"] is False
    assert weights.read_bytes() == b"bit rot"
    assert not (folder / "model" / "weights.gguf.damaged").exists()


def test_matching_file_and_uncovered_file_are_left_alone(tmp_path):
    folder = _suite(tmp_path)
    runner = FakePar2()
    parity = _parity(tmp_path, runner)
    assert parity.repair("01-llms/model/weights.gguf")["message"].startswith("No repair files")
    parity.build("01-llms")
    calls = len(runner.calls)
    assert parity.repair("01-llms/model/weights.gguf")["ok"] is True
    assert len(runner.calls) == calls
    assert (folder / "model" / "weights.gguf").read_bytes().startswith(b"original")


def test_percent_zero_builds_nothing(tmp_path):
    folder = _suite(tmp_path)
    runner = FakePar2()
    result = _parity(tmp_path, runner, percent=0).build("01-llms")
    assert result["built"] == 0 and runner.calls == []
    assert not (folder / PARITY_DIR).exists()


def test_rerun_skips_unchanged_sets_and_rebuilds_changed_ones(tmp_path):
    folder = _suite(tmp_path)
    runner = FakePar2()
    parity = _parity(tmp_path, runner)
    parity.build("01-llms")
    again = parity.build("01-llms")
    assert again == {**again, "built": 0, "skipped": 1}
    (folder / "model" / "extra.txt").write_text("new", encoding="utf-8")
    third = parity.build("01-llms")
    assert third["built"] == 1


def test_busy_queue_missing_par2_and_escape_are_refused(tmp_path):
    _suite(tmp_path)
    with pytest.raises(ParityError) as busy:
        _parity(tmp_path, FakePar2(), busy=lambda: True).build("01-llms")
    assert busy.value.status == 409
    with pytest.raises(ParityError) as missing:
        _parity(tmp_path, FakePar2(), which=lambda name: None).build("01-llms")
    assert "par2 is not installed" in missing.value.message
    with pytest.raises(ParityError):
        _parity(tmp_path, FakePar2()).build("../outside")


def test_hashes_and_manifest_ignore_parity_files(tmp_path):
    folder = _suite(tmp_path)
    _parity(tmp_path, FakePar2()).build("01-llms")
    (folder / "model" / "weights.gguf.damaged").write_bytes(b"left over")
    generate_sums(folder, tmp_path)
    sums = (folder / "SHA256SUMS").read_text(encoding="ascii")
    assert ".parity" not in sums and ".damaged" not in sums
    assert verify_sums(folder)["ok"] is True
    paths = [row["path"] for row in _files_for(tmp_path, "01-llms")]
    assert paths and not any(".parity" in path for path in paths)


def test_large_folders_split_into_sets():
    names = [f"file-{n:05d}.bin" for n in range(450)]
    sets = _chunks(names)
    assert [len(part) for part in sets] == [200, 200, 50]
    long_names = ["x" * 3000 + str(n) for n in range(10)]
    assert all(sum(len(name) + 1 for name in part) <= 20000 for part in _chunks(long_names))


def test_routes_and_setting(tmp_path):
    app = create_app(make_config(tmp_path))
    _suite(tmp_path / "nas")
    runner = FakePar2()
    with TestClient(app) as client:
        assert client.post("/api/settings", json={"parity_percent": 40}, headers=AUTH).status_code == 400
        assert client.post("/api/settings", json={"parity_percent": 5}, headers=AUTH).status_code == 200
        app.state.parity.runner = runner
        app.state.parity.which = lambda name: "/usr/bin/par2"
        built = client.post("/api/parity/build", json={"path": "01-llms"}, headers=AUTH)
        assert built.status_code == 200 and built.json()["built"] == 1
        status = client.get("/api/parity/status", params={"path": "01-llms"}, headers=AUTH).json()
        assert status["sets"] == 1 and status["files"] == 2 and status["percent"] == 5
        (tmp_path / "nas" / "01-llms" / "model" / "config.json").write_text("broken", encoding="utf-8")
        fixed = client.post("/api/parity/repair", json={"path": "01-llms/model/config.json"}, headers=AUTH)
        assert fixed.json()["repaired"] is True
        assert client.post("/api/parity/build", json={"path": "../x"}, headers=AUTH).status_code == 400
        assert "par2" in client.get("/api/snapshot", headers=AUTH).json()["prereqs"]
