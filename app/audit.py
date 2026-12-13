"""An append-only audit log for team mode.

Each line is one JSON object: time, actor, role, action, target, detail, client
and status. Every line also carries ``prev``, the SHA-256 of the line before it
(or of the empty string for the first line of the log), and ``hash``, the SHA-256
of its own content. Editing, removing or reordering a line breaks the chain, and
``verify_chain`` reports the first line that no longer fits.

The log lives in the app's data folder, never in the archive, and rotates to
``audit.log.1`` when it passes a size cap. The rotated file keeps its chain, and the
new file starts from the hash of the last rotated line, so the two still link up.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

AUDIT_NAME = "audit.log"
MAX_BYTES = 5 * 1024 * 1024
GENESIS = hashlib.sha256(b"").hexdigest()
FIELDS = ("time", "actor", "role", "action", "target", "detail", "client", "status")
MAX_FIELD = 500


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _clip(value) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\r", " ").replace("\n", " ")
    return text[:MAX_FIELD]


def _digest(entry: dict) -> str:
    body = {key: entry.get(key) for key in (*FIELDS, "prev")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


class AuditLog:
    def __init__(self, data_dir: str | os.PathLike, max_bytes: int = MAX_BYTES, clock=_now):
        self.path = Path(data_dir) / AUDIT_NAME
        self.max_bytes = max_bytes
        self.clock = clock
        self._lock = threading.Lock()
        self._last: str | None = None

    @property
    def rotated(self) -> Path:
        return self.path.with_name(AUDIT_NAME + ".1")

    def _last_hash(self) -> str:
        if self._last is not None:
            return self._last
        for path in (self.path, self.rotated):
            last = _last_line(path)
            if last:
                try:
                    self._last = json.loads(last).get("hash") or GENESIS
                except ValueError:
                    self._last = hashlib.sha256(last.encode("utf-8")).hexdigest()
                return self._last
        self._last = GENESIS
        return self._last

    def write(self, actor: str, action: str, *, role: str = "", target: str = "", detail: str = "", client: str = "", status: int | str = "") -> dict:
        with self._lock:
            entry = {
                "time": self.clock(),
                "actor": _clip(actor),
                "role": _clip(role),
                "action": _clip(action),
                "target": _clip(target),
                "detail": _clip(detail),
                "client": _clip(client),
                "status": _clip(status),
                "prev": self._last_hash(),
            }
            entry["hash"] = _digest(entry)
            line = json.dumps(entry, separators=(",", ":"), ensure_ascii=False) + "\n"
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.is_file() and self.path.stat().st_size + len(line.encode("utf-8")) > self.max_bytes:
                os.replace(self.path, self.rotated)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(line)
            self._last = entry["hash"]
            return entry

    def _entries(self) -> list[dict]:
        rows: list[dict] = []
        for path in (self.rotated, self.path):
            if not path.is_file():
                continue
            with path.open(encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        rows.append({"action": "unreadable line", "detail": line[:MAX_FIELD]})
        return rows

    def read(self, limit: int = 100, offset: int = 0, actor: str = "", action: str = "") -> dict:
        """Newest first. ``action`` matches any part of the action text."""
        limit = max(1, min(1000, int(limit or 100)))
        offset = max(0, int(offset or 0))
        rows = list(reversed(self._entries()))
        if actor:
            rows = [row for row in rows if row.get("actor") == actor]
        if action:
            needle = action.lower()
            rows = [row for row in rows if needle in str(row.get("action") or "").lower()]
        page = rows[offset : offset + limit]
        return {"entries": [{key: row.get(key) for key in FIELDS} for row in page], "total": len(rows), "offset": offset, "limit": limit}

    def verify_chain(self) -> dict:
        """Check that every line's hash is right and that each links to the one before it."""
        rows = self._entries()
        if not rows:
            return {"ok": True, "lines": 0, "message": "The audit log is empty."}
        prev = rows[0].get("prev") if self.rotated.is_file() else GENESIS
        if not self.rotated.is_file() and rows[0].get("prev") != GENESIS:
            return {"ok": False, "lines": len(rows), "broken_at": 1, "message": "The first line does not start the chain, so earlier lines were removed."}
        for index, row in enumerate(rows, start=1):
            if row.get("prev") != prev:
                message = f"Line {index} does not follow the line before it. A line was removed, added or moved."
                return {"ok": False, "lines": len(rows), "broken_at": index, "message": message}
            if row.get("hash") != _digest(row):
                return {"ok": False, "lines": len(rows), "broken_at": index, "message": f"Line {index} was changed after it was written."}
            prev = row["hash"]
        return {"ok": True, "lines": len(rows), "message": f"All {len(rows)} lines check out."}


def _last_line(path: Path) -> str:
    if not path.is_file():
        return ""
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        chunk = min(size, 64 * 1024)
        handle.seek(size - chunk)
        lines = [line for line in handle.read().decode("utf-8", "replace").splitlines() if line.strip()]
    return lines[-1] if lines else ""
