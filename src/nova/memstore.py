"""NOVA's memory store (memory.db): facts with tags, full-text search, a character budget, the user model.

Scripts that read memory straight from the file (a memory hook, the memory pass, pruning) work against
memory.db by path alone.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from urllib.parse import quote

from .config import Config

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_sessions (
  id TEXT PRIMARY KEY,
  cursor_session_id TEXT,
  last_offset INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
  updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS memory_messages (
  id TEXT PRIMARY KEY,
  session_id TEXT REFERENCES memory_sessions(id),
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  embedding BLOB,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS memory_conclusions (
  id TEXT PRIMARY KEY,
  session_id TEXT REFERENCES memory_sessions(id),
  content TEXT NOT NULL,
  tags TEXT NOT NULL DEFAULT '[]',
  embedding BLOB,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
  updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
  content,
  content_type,
  source_id,
  tokenize='porter ascii'
);

CREATE INDEX IF NOT EXISTS idx_memory_conclusions_session
  ON memory_conclusions(session_id);
CREATE INDEX IF NOT EXISTS idx_memory_messages_session
  ON memory_messages(session_id);
"""

BOOKKEEPING = ("consolidated", "user_model")
MAX_BATCH = 50


class BudgetExceeded(Exception):
    """A new fact would go over the memory budget."""


def open_memory(path: Path, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        db = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=5,
                             check_same_thread=False)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=5, check_same_thread=False)
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        db.commit()
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=5000")
    return db


def budget(db: sqlite3.Connection, budget_chars: int) -> dict:
    # bookkeeping entries are exempt on write, so they must be excluded here too
    total = db.execute(
        "SELECT COALESCE(SUM(LENGTH(content)), 0) FROM memory_conclusions mc WHERE NOT EXISTS ("
        "SELECT 1 FROM json_each(CASE WHEN json_valid(mc.tags) THEN mc.tags ELSE '[]' END) "
        "WHERE value IN ('consolidated', 'user_model'))"
    ).fetchone()[0]
    return {"totalChars": total, "budget": budget_chars, "remaining": max(0, budget_chars - total)}


def resolve_session(db: sqlite3.Connection, cursor_session_id: str | None) -> str | None:
    """A caller's session id → the internal memory_sessions.id (created on first use)."""
    if not cursor_session_id:
        return None
    row = db.execute("SELECT id FROM memory_sessions WHERE cursor_session_id = ?",
                     (cursor_session_id,)).fetchone()
    if row:
        return row[0]
    session = str(uuid.uuid4())
    db.execute("INSERT INTO memory_sessions (id, cursor_session_id) VALUES (?, ?)", (session, cursor_session_id))
    db.commit()
    return session


def _store(db: sqlite3.Connection, content: str, tags: list[str], session: str | None,
           fact_id: str | None, budget_chars: int) -> str:
    fact_id = fact_id or str(uuid.uuid4())
    bookkeeping = any(tag in BOOKKEEPING for tag in tags)
    exists = db.execute("SELECT 1 FROM memory_conclusions WHERE id = ?", (fact_id,)).fetchone()
    if not exists and not bookkeeping:
        used = budget(db, budget_chars)
        if len(content) > used["remaining"]:
            raise BudgetExceeded(
                f"Memory at {used['totalChars']}/{used['budget']} chars. Adding this entry "
                f"({len(content)} chars) would exceed limit. Consolidate: merge overlapping entries or "
                "remove stale facts using memory_batch, then retry.")
    db.execute(
        "INSERT INTO memory_conclusions (id, session_id, content, tags) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET content = excluded.content, tags = excluded.tags, "
        "updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')",
        (fact_id, session, content, json.dumps(tags)))
    db.execute("DELETE FROM memory_fts WHERE source_id = ?", (fact_id,))
    db.execute("INSERT INTO memory_fts (content, content_type, source_id) VALUES (?, 'conclusion', ?)",
               (content, fact_id))
    return fact_id


def store(db: sqlite3.Connection, content: str, tags: list[str], session: str | None,
          fact_id: str | None = None, *, budget_chars: int) -> str:
    try:
        fact_id = _store(db, content, tags, session, fact_id, budget_chars)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return fact_id


def _delete(db: sqlite3.Connection, fact_id: str) -> bool:
    if db.execute("SELECT 1 FROM memory_conclusions WHERE id = ?", (fact_id,)).fetchone() is None:
        return False
    db.execute("DELETE FROM memory_conclusions WHERE id = ?", (fact_id,))
    db.execute("DELETE FROM memory_fts WHERE source_id = ?", (fact_id,))
    return True


def delete(db: sqlite3.Connection, fact_id: str) -> bool:
    found = _delete(db, fact_id)
    db.commit()
    return found


def _fts_query(query: str) -> str:
    # every token quoted, so nothing typed can act as FTS syntax
    return " ".join('"' + token.replace('"', '""') + '"' for token in query.strip().split())


def search(db: sqlite3.Connection, query: str, limit: int = 10) -> list[dict]:
    try:
        rows = db.execute(
            "SELECT source_id AS id, content, content_type, source_id, rank FROM memory_fts "
            "WHERE memory_fts MATCH ? ORDER BY rank LIMIT ?", (_fts_query(query), limit)).fetchall()
    except sqlite3.Error:
        # fall back to LIKE when FTS5 still rejects the query
        like = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows = db.execute(
            "SELECT id AS id, content, 'conclusion' AS content_type, id AS source_id, 0 AS rank "
            "FROM memory_conclusions WHERE content LIKE ? ESCAPE '\\' LIMIT ?", (like, limit)).fetchall()
    return [dict(row) for row in rows]


def user_model(db: sqlite3.Connection) -> str:
    try:
        row = db.execute(
            "SELECT mc.content FROM memory_conclusions mc, json_each(mc.tags) je "
            "WHERE je.value = 'user_model' ORDER BY mc.updated_at DESC LIMIT 1").fetchone()
        if row:
            return row[0]
    except sqlite3.Error:
        pass  # malformed tags JSON: fall through to recent facts
    recent = db.execute("SELECT content FROM memory_conclusions ORDER BY updated_at DESC LIMIT 20").fetchall()
    return "\n".join(f"- {r[0]}" for r in recent) or "No memory yet."


def batch(db: sqlite3.Connection, operations: list, budget_chars: int) -> list[str]:
    """memory_batch: all operations or none."""
    if not operations:
        raise ValueError("operations array is required")
    if len(operations) > MAX_BATCH:
        raise ValueError("max 50 operations per batch")
    results: list[str] = []
    try:
        for op in operations:
            op = op if isinstance(op, dict) else {}
            action = str(op.get("action") or "")
            if action == "delete":
                fact_id = str(op.get("id") or "")
                if not fact_id:
                    raise ValueError("id is required for delete")
                results.append(f"deleted: {fact_id}" if _delete(db, fact_id) else f"not found: {fact_id}")
            elif action == "store":
                content = str(op.get("content") or "").strip()
                if not content:
                    raise ValueError("content is required for store")
                tags = [str(t) for t in op.get("tags") or []] if isinstance(op.get("tags"), list) else []
                session = op.get("session_id") if isinstance(op.get("session_id"), str) else None
                results.append(f"stored: {_store(db, content, tags, resolve_session(db, session), None, budget_chars)}")
            else:
                raise ValueError(f"Unknown action: {action}")
        db.commit()
    except BaseException:
        db.rollback()
        raise
    used = budget(db, budget_chars)
    results.append(f"\nBudget: {used['totalChars']}/{used['budget']} chars ({used['remaining']} remaining)")
    return results
