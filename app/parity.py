"""PAR2 repair files for archived folders, built and used through the optional par2 tool."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from app.paths import resolve_under

PARITY_DIR = ".parity"
INDEX_NAME = "PARITY-INDEX.json"
BUILDING = ".building"
MAX_SET_FILES = 200
MAX_SET_CHARS = 20000  # keeps one par2 command under the Windows command line limit
MAX_PERCENT = 30
PAR2_MISSING = "par2 is not installed. Install par2cmdline (brew install par2, or apt install par2) and try again."


class ParityError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def default_runner(argv: list[str], cwd: str) -> tuple[int, str, str]:
    try:
        done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False)  # noqa: S603
    except OSError as exc:
        return 127, "", str(exc)
    return done.returncode, done.stdout, done.stderr


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _chunks(rels: list[str]) -> list[list[str]]:
    sets: list[list[str]] = []
    current: list[str] = []
    chars = 0
    for rel in rels:
        if current and (len(current) >= MAX_SET_FILES or chars + len(rel) + 1 > MAX_SET_CHARS):
            sets.append(current)
            current, chars = [], 0
        current.append(rel)
        chars += len(rel) + 1
    if current:
        sets.append(current)
    return sets


def read_index(folder: Path) -> dict:
    try:
        data = json.loads((folder / PARITY_DIR / INDEX_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"sets": {}}
    if not isinstance(data, dict) or not isinstance(data.get("sets"), dict):
        return {"sets": {}}
    return data


def _write_index(folder: Path, index: dict) -> None:
    target = folder / PARITY_DIR / INDEX_NAME
    temp = target.with_name(INDEX_NAME + ".tmp")
    temp.write_text(json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temp, target)


class Parity:
    def __init__(
        self,
        base_getter: Callable[[], str],
        percent_getter: Callable[[], int],
        busy: Callable[[], bool] = lambda: False,
        runner: Callable[[list[str], str], tuple[int, str, str]] | None = None,
        which: Callable[[str], str | None] = shutil.which,
        clock: Callable[[], float] = time.time,
    ):
        self.base_getter = base_getter
        self.percent_getter = percent_getter
        self.busy = busy
        self.runner = runner or default_runner
        self.which = which
        self.clock = clock

    def _folder(self, rel: str) -> Path:
        try:
            folder = Path(resolve_under(self.base_getter(), rel or ""))
        except ValueError as exc:
            raise ParityError(str(exc)) from exc
        if not folder.is_dir():
            raise ParityError("That folder does not exist on the archive.", 404)
        return folder

    def _par2(self) -> str:
        exe = self.which("par2")
        if not exe:
            raise ParityError(PAR2_MISSING)
        return exe

    def percent(self) -> int:
        try:
            return max(0, min(MAX_PERCENT, int(self.percent_getter() or 0)))
        except (TypeError, ValueError):
            return 0

    def status(self, rel: str) -> dict:
        folder = self._folder(rel)
        index = read_index(folder)
        sets = index["sets"]
        return {
            "path": rel,
            "percent": self.percent(),
            "par2_found": bool(self.which("par2")),
            "sets": len(sets),
            "files": sum(len(row.get("files") or []) for row in sets.values()),
            "built_at": index.get("built_at"),
        }

    def build(self, rel: str) -> dict:
        from app.hashing import _iter_files

        percent = self.percent()
        if percent <= 0:
            return {"path": rel, "built": 0, "skipped": 0, "sets": 0, "message": "Repair files are off. Set a parity percent in Settings first."}
        folder = self._folder(rel)
        if self.busy():
            raise ParityError("Downloads are running. Build repair files when the queue is idle.", 409)
        exe = self._par2()
        files = _iter_files(folder)
        rels = [path.relative_to(folder).as_posix() for path in files]
        if not rels:
            return {"path": rel, "built": 0, "skipped": 0, "sets": 0, "message": "That folder has no files to protect."}
        parity_dir = folder / PARITY_DIR
        building = parity_dir / BUILDING
        building.mkdir(parents=True, exist_ok=True)
        index = read_index(folder)
        old_sets = index["sets"]
        new_sets: dict[str, dict] = {}
        built = skipped = 0
        for number, members in enumerate(_chunks(rels)):
            name = f"set-{number:04d}"
            rows = [{"path": member, "size": (folder / member).stat().st_size} for member in members]
            previous = old_sets.get(name) or {}
            same = previous.get("percent") == percent and [(row.get("path"), row.get("size")) for row in previous.get("files") or []] == [
                (row["path"], row["size"]) for row in rows
            ]
            if same and (parity_dir / f"{name}.par2").exists():
                new_sets[name] = previous
                skipped += 1
                continue
            for row in rows:
                row["sha256"] = sha256_file(folder / row["path"])
            for stale in building.glob(f"{name}*.par2"):
                stale.unlink()
            argv = [exe, "create", f"-r{percent}", "-B", ".", "-q", f"{PARITY_DIR}/{BUILDING}/{name}.par2", "--", *members]
            code, out, err = self.runner(argv, str(folder))
            made = sorted(building.glob(f"{name}*.par2"))
            if code != 0 or not made:
                for stale in made:
                    stale.unlink()
                detail = (err or out or "").strip().splitlines()[-1:] or [f"exit code {code}"]
                raise ParityError(f"par2 could not build repair files for {name}: {detail[0]}", 502)
            for stale in parity_dir.glob(f"{name}*.par2"):
                stale.unlink()
            for path in made:
                os.replace(path, parity_dir / path.name)
            new_sets[name] = {"percent": percent, "files": rows, "built_at": self.clock()}
            built += 1
            index["sets"] = {**new_sets, **{key: value for key, value in old_sets.items() if key not in new_sets}}
            _write_index(folder, index)  # saved after every set, so a stopped build resumes
        for name in set(old_sets) - set(new_sets):
            for stale in parity_dir.glob(f"{name}*.par2"):
                stale.unlink()
        index["sets"] = new_sets
        index["built_at"] = self.clock()
        index["percent"] = percent
        _write_index(folder, index)
        with_suppressed_rmdir(building)
        message = f"Repair files cover {len(rels)} files in {len(new_sets)} sets."
        return {"path": rel, "built": built, "skipped": skipped, "sets": len(new_sets), "message": message}

    def _covering(self, target: Path) -> tuple[Path, str, dict] | None:
        base = Path(self.base_getter()).resolve()
        folder = target.parent
        while True:
            index = read_index(folder)
            rel = target.relative_to(folder).as_posix()
            for name, row in index["sets"].items():
                for entry in row.get("files") or []:
                    if entry.get("path") == rel:
                        return folder, name, entry
            if folder.resolve() == base or folder.parent == folder:
                return None
            folder = folder.parent

    def repair(self, rel: str) -> dict:
        try:
            target = Path(resolve_under(self.base_getter(), rel or ""))
        except ValueError as exc:
            raise ParityError(str(exc)) from exc
        found = self._covering(target)
        if found is None:
            return {"path": rel, "repaired": False, "message": "No repair files cover that file. Build them for its folder first."}
        folder, name, entry = found
        expected = str(entry.get("sha256") or "").lower()
        if target.is_file() and sha256_file(target) == expected:
            return {"path": rel, "repaired": False, "ok": True, "message": "That file already matches its recorded hash."}
        if self.busy():
            raise ParityError("Downloads are running. Repair the file when the queue is idle.", 409)
        exe = self._par2()
        damaged = target.with_name(target.name + ".damaged")
        had_copy = target.exists()
        if had_copy:
            os.replace(target, damaged)  # the damaged bytes stay until the repaired copy is proven
        argv = [exe, "repair", "-B", ".", "-q", f"{PARITY_DIR}/{name}.par2"]
        if had_copy:
            argv += ["--", damaged.relative_to(folder).as_posix()]
        code, out, err = self.runner(argv, str(folder))
        if target.is_file() and sha256_file(target) == expected:
            if had_copy:
                damaged.unlink()
            return {"path": rel, "repaired": True, "ok": True, "message": "The file was rebuilt and matches its recorded hash."}
        if target.exists():
            target.unlink()
        if had_copy:
            os.replace(damaged, target)
        detail = (err or out or "").strip().splitlines()[-1:] or [f"exit code {code}"]
        return {"path": rel, "repaired": False, "ok": False, "message": f"par2 could not rebuild the file, so the original was put back: {detail[0]}"}


def with_suppressed_rmdir(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.rmdir()
