"""Offline search over model cards, READMEs and the catalog.

The index is a SQLite FTS5 database in the app's data folder (data/search.db), never
in the archive. It holds two kinds of rows:

* one row per catalog item, from its name, maker, family, license, source and note,
  so search works before anything is downloaded;
* one row per Markdown file found in an archived item's folder (README.md, model
  cards and other ``*.md`` files), capped in size and count per item.

Rebuilding is incremental: a file whose size and modification time have not changed
is not read again. Search terms are always quoted before they reach FTS5, so a user's
text can never be read as FTS query syntax.
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from app.paths import join_path

DB_NAME = "search.db"
MAX_FILE_BYTES = 512 * 1024
MAX_FILES_PER_ITEM = 20
MAX_DEPTH = 3
MAX_TERMS = 12
MAX_LIMIT = 100
SKIP_DIRS = frozenset({".git", ".cache", "__pycache__", "node_modules", ".huggingface"})
CARD_NAMES = ("readme", "model_card", "modelcard", "model-card")
WORD = re.compile(r"\w+", re.UNICODE)
SEARCH_SQL = (
    "SELECT item_id, name, path, snippet(docs, 4, '[', ']', ' ... ', 16), bm25(docs) "
    "FROM docs WHERE docs MATCH ? ORDER BY bm25(docs) LIMIT ?"
)


def _iso(epoch: float | None) -> str:
    if not epoch:
        return ""
    return datetime.fromtimestamp(epoch, UTC).replace(microsecond=0).isoformat()


def fts_query(text: str) -> str:
    """Turn user text into a safe FTS5 query: every word quoted, all must match, the last may be a prefix."""
    terms = [term for term in WORD.findall(text or "")][:MAX_TERMS]
    if not terms:
        return ""
    quoted = ['"' + term.replace('"', '""') + '"' for term in terms]
    quoted[-1] += "*"
    return " ".join(quoted)


def _card_files(folder: Path) -> list[Path]:
    """Markdown files in an item folder, model cards first, shallow and capped."""
    found: list[Path] = []
    if not folder.is_dir():
        return found
    base_depth = len(folder.parts)
    real_folder = folder.resolve()
    for root, dirs, files in os.walk(folder):
        dirs[:] = sorted(name for name in dirs if name not in SKIP_DIRS and not name.startswith("."))
        if len(Path(root).parts) - base_depth >= MAX_DEPTH:
            dirs[:] = []
        for name in sorted(files):
            if name.lower().endswith(".md"):
                path = Path(root) / name
                # A link could point at any file on the computer, and the index shows its text.
                if path.is_symlink() or not path.resolve().is_relative_to(real_folder):
                    continue
                found.append(path)
    found.sort(key=lambda path: (not path.stem.lower().startswith(CARD_NAMES), len(path.parts), str(path).lower()))
    return found[:MAX_FILES_PER_ITEM]


def _read_text(path: Path) -> str:
    with path.open("rb") as handle:
        data = handle.read(MAX_FILE_BYTES)
    return data.decode("utf-8", "replace")


class SearchIndex:
    def __init__(self, data_dir: str | os.PathLike, clock=time.time):
        self.path = Path(data_dir) / DB_NAME
        self.clock = clock
        self._lock = threading.Lock()
        self._last = {"built_at": None, "files_read": 0, "files_skipped": 0, "items": 0, "seconds": 0.0, "errors": []}

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        conn.execute("CREATE TABLE IF NOT EXISTS files (key TEXT PRIMARY KEY, item_id TEXT, mtime REAL, size INTEGER)")
        conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS docs USING fts5(key UNINDEXED, item_id UNINDEXED, name, path UNINDEXED, body, tokenize='unicode61')")
        conn.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
        return conn

    def _put(self, conn: sqlite3.Connection, key: str, item_id: str, name: str, path: str, body: str, mtime: float, size: int) -> None:
        conn.execute("DELETE FROM docs WHERE key = ?", (key,))
        conn.execute("INSERT INTO docs (key, item_id, name, path, body) VALUES (?, ?, ?, ?, ?)", (key, item_id, name, path, body))
        conn.execute("INSERT OR REPLACE INTO files (key, item_id, mtime, size) VALUES (?, ?, ?, ?)", (key, item_id, mtime, size))

    def build(self, items: list[dict], records: dict | None, base_dir: str | None) -> dict:
        """Index the catalog rows and the Markdown files in each item's folder that exists."""
        started = self.clock()
        read = skipped = 0
        errors: list[str] = []
        seen: set[str] = set()
        with self._lock:
            conn = self._connect()
            try:
                known = {row[0]: (row[1], row[2]) for row in conn.execute("SELECT key, mtime, size FROM files")}
                for item in items:
                    item_id = str(item.get("id") or "")
                    if not item_id:
                        continue
                    name = str(item.get("name") or item_id)
                    key = f"catalog:{item_id}"
                    seen.add(key)
                    body = " ".join(
                        str(item.get(field) or "")
                        for field in ("name", "maker", "model_family", "license", "src", "category", "section", "note")
                    )
                    self._put(conn, key, item_id, name, "", body, 0.0, len(body))
                    rel = item.get("relpath") or ""
                    if not base_dir or not rel:
                        continue
                    try:
                        folder = Path(join_path(base_dir, rel))
                    except ValueError:
                        continue
                    try:
                        cards = _card_files(folder)
                    except OSError as exc:
                        errors.append(f"{name}: {exc.__class__.__name__}")
                        continue
                    for path in cards:
                        try:
                            info = path.stat()
                        except OSError:
                            continue
                        key = f"file:{path}"
                        seen.add(key)
                        if known.get(key) == (info.st_mtime, info.st_size):
                            skipped += 1
                            continue
                        try:
                            text = _read_text(path)
                        except OSError as exc:
                            errors.append(f"{path.name}: {exc.__class__.__name__}")
                            continue
                        self._put(conn, key, item_id, name, str(path), text, info.st_mtime, info.st_size)
                        read += 1
                for key in set(known) - seen:
                    conn.execute("DELETE FROM docs WHERE key = ?", (key,))
                    conn.execute("DELETE FROM files WHERE key = ?", (key,))
                now = self.clock()
                conn.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('built_at', ?)", (str(now),))
                conn.commit()
            finally:
                conn.close()
        self._last = {
            "built_at": now,
            "files_read": read,
            "files_skipped": skipped,
            "items": len(items),
            "seconds": round(now - started, 3),
            "errors": errors[:20],
        }
        return self.status()

    def search(self, text: str, limit: int = 20) -> dict:
        query = fts_query(text)
        limit = max(1, min(MAX_LIMIT, int(limit or 20)))
        if not query:
            return {"query": text or "", "results": [], "message": "Type a word to search for."}
        if not self.path.is_file():
            return {"query": text, "results": [], "message": "The search index is not built yet."}
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(SEARCH_SQL, (query, limit)).fetchall()
            except sqlite3.Error:
                return {"query": text, "results": [], "message": "That search could not be run. Try plainer words."}
            finally:
                conn.close()
        results = _rows(rows)
        return {"query": text, "results": results, "message": "" if results else "Nothing matched."}

    def status(self) -> dict:
        built = self._last.get("built_at")
        docs = files = 0
        if self.path.is_file():
            with self._lock:
                conn = self._connect()
                try:
                    docs = conn.execute("SELECT COUNT(*) FROM files WHERE key LIKE 'catalog:%'").fetchone()[0]
                    files = conn.execute("SELECT COUNT(*) FROM files WHERE key LIKE 'file:%'").fetchone()[0]
                    if not built:
                        row = conn.execute("SELECT v FROM meta WHERE k = 'built_at'").fetchone()
                        built = float(row[0]) if row else None
                except sqlite3.Error:
                    pass
                finally:
                    conn.close()
        return {
            "built": bool(built),
            "built_at": _iso(built),
            "catalog_rows": docs,
            "card_files": files,
            "last_run": {key: value for key, value in self._last.items() if key != "built_at"},
        }


def search_readonly(data_dir: str | os.PathLike, text: str, limit: int = 20) -> dict:
    """Search without writing anything, for the MCP server. Opens the database read-only."""
    path = Path(data_dir) / DB_NAME
    query = fts_query(text)
    limit = max(1, min(MAX_LIMIT, int(limit or 20)))
    if not query:
        return {"query": text or "", "results": [], "message": "Give a word to search for."}
    if not path.is_file():
        return {"query": text, "results": [], "message": "The search index is not built yet. Build it from the app."}
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error:
        return {"query": text, "results": [], "message": "The search index could not be opened."}
    try:
        rows = conn.execute(SEARCH_SQL, (query, limit)).fetchall()
    except sqlite3.Error:
        return {"query": text, "results": [], "message": "That search could not be run. Try plainer words."}
    finally:
        conn.close()
    results = _rows(rows)
    return {"query": text, "results": results, "message": "" if results else "Nothing matched."}


def _rows(rows) -> list[dict]:
    return [
        {"item_id": item_id, "name": name, "path": path, "source": "file" if path else "catalog", "snippet": snippet, "score": round(-score, 4)}
        for item_id, name, path, snippet, score in rows
    ]
