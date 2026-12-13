"""Download logs kept on the archive, so a crash or restart does not erase why a transfer failed.

Each item appends to <archive>/.logs/<item-id>.log. A file past 2 MB rotates once to
.log.1, so at most two generations stay. The live view still reads the in-memory tail.
Logs never go into _archive_state.json, the manifest or a mirror.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from app.paths import join_path, long_path

LOG_DIR = ".logs"
MAX_BYTES = 2 * 1024 * 1024
TAIL_LINES = 300
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]")


def log_name(item_id: str) -> str:
    safe = re.sub(r"\.{2,}", "_", _UNSAFE.sub("_", str(item_id or "")))[:120].strip(".") or "item"
    return safe + ".log"


class LogStore:
    def __init__(self, base_dir_getter, max_bytes: int = MAX_BYTES):
        self._base = base_dir_getter
        self.max_bytes = max_bytes
        self.offline_error = ""

    def path(self, item_id: str) -> Path:
        return Path(long_path(join_path(join_path(self._base(), LOG_DIR), log_name(item_id))))

    def append(self, item_id: str, lines: list[str]) -> bool:
        """Append lines and flush. False when the archive cannot take the write."""
        if not lines:
            return True
        target = self.path(item_id)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_file() and target.stat().st_size >= self.max_bytes:
                os.replace(target, str(target) + ".1")
            with target.open("a", encoding="utf-8", newline="\n") as handle:
                for line in lines:
                    handle.write(line.replace("\r", " ").replace("\n", " ") + "\n")
                handle.flush()
            self.offline_error = ""
            return True
        except OSError as exc:
            self.offline_error = str(exc)
            return False

    def tail(self, item_id: str, limit: int = TAIL_LINES) -> list[str]:
        target = self.path(item_id)
        lines: list[str] = []
        for candidate in (Path(str(target) + ".1"), target):
            try:
                with candidate.open("r", encoding="utf-8", errors="replace") as handle:
                    lines.extend(row.rstrip("\n") for row in handle)
            except OSError:
                continue
        return lines[-limit:]
