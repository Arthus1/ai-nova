import json
import sqlite3

import pytest

from nova import memstore
from nova.config import Config

TABLES = {
    "memory_sessions": ["id", "cursor_session_id", "last_offset", "created_at", "updated_at"],
    "memory_messages": ["id", "session_id", "role", "content", "embedding", "created_at"],
    "memory_conclusions": ["id", "session_id", "content", "tags", "embedding", "created_at", "updated_at"],
    "memory_fts": ["content", "content_type", "source_id"],
}
BUDGET = 1000


@pytest.fixture
def db(tmp_path):
    return memstore.open_memory(tmp_path / "memory.db")


def test_schema(db):
    for table, columns in TABLES.items():
        assert [r[1] for r in db.execute(f"PRAGMA table_info({table})")] == columns


def test_readonly_open_cannot_write(tmp_path):
    memstore.open_memory(tmp_path / "m.db")
    ro = memstore.open_memory(tmp_path / "m.db", readonly=True)
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("DELETE FROM memory_conclusions")


def test_store_and_search_and_fts_in_step(db):
    fid = memstore.store(db, "Ollama binds 127.0.0.1 only", ["environment"], None, budget_chars=BUDGET)
    hits = memstore.search(db, "ollama binds")
    assert hits == [{"id": fid, "content": "Ollama binds 127.0.0.1 only", "content_type": "conclusion",
                     "source_id": fid, "rank": hits[0]["rank"]}]
    memstore.store(db, "Ollama listens on the LAN now", ["environment"], None, fact_id=fid, budget_chars=BUDGET)
    assert [h["content"] for h in memstore.search(db, "ollama")] == ["Ollama listens on the LAN now"]
    assert db.execute("SELECT count(*) FROM memory_fts").fetchone()[0] == 1
    assert json.loads(db.execute("SELECT tags FROM memory_conclusions").fetchone()[0]) == ["environment"]


def test_search_and_matching(db):
    memstore.store(db, "alpha beta gamma", [], None, budget_chars=BUDGET)
    memstore.store(db, "alpha only here", [], None, budget_chars=BUDGET)
    assert [h["content"] for h in memstore.search(db, "alpha beta")] == ["alpha beta gamma"]
    assert len(memstore.search(db, "alpha")) == 2


@pytest.mark.parametrize("query", ['"', 'a* OR -b', "NEAR(", "x" * 10000, "col:val", "  "])
def test_search_hostile_queries(db, query):
    memstore.store(db, 'a "quoted" fact with NEAR( and col:val', [], None, budget_chars=BUDGET)
    assert isinstance(memstore.search(db, query), list)


def test_search_limit(db):
    for i in range(5):
        memstore.store(db, f"fact number {i}", [], None, budget_chars=BUDGET)
    assert len(memstore.search(db, "fact", 3)) == 3


def test_budget_exempts_bookkeeping(db):
    memstore.store(db, "x" * 300, ["fact"], None, budget_chars=BUDGET)
    memstore.store(db, "y" * 5000, ["consolidated"], None, budget_chars=BUDGET)
    memstore.store(db, "z" * 5000, ["user_model"], None, budget_chars=BUDGET)
    assert memstore.budget(db, BUDGET) == {"totalChars": 300, "budget": BUDGET, "remaining": 700}


def test_budget_exceeded_text(db):
    memstore.store(db, "x" * 900, [], None, budget_chars=BUDGET)
    with pytest.raises(memstore.BudgetExceeded) as err:
        memstore.store(db, "y" * 200, [], None, budget_chars=BUDGET)
    assert str(err.value) == (
        "Memory at 900/1000 chars. Adding this entry (200 chars) would exceed limit. "
        "Consolidate: merge overlapping entries or remove stale facts using memory_batch, then retry.")
    # an update of an existing fact is not budget-checked
    fid = db.execute("SELECT id FROM memory_conclusions").fetchone()[0]
    memstore.store(db, "w" * 950, [], None, fact_id=fid, budget_chars=BUDGET)


def test_delete(db):
    fid = memstore.store(db, "to go", [], None, budget_chars=BUDGET)
    assert memstore.delete(db, fid) is True
    assert memstore.search(db, "go") == [] and memstore.delete(db, fid) is False


def test_batch_lines_and_atomicity(db):
    keep = memstore.store(db, "keep me", [], None, budget_chars=BUDGET)
    lines = memstore.batch(db, [{"action": "store", "content": "new one", "tags": ["t"]},
                                {"action": "delete", "id": keep},
                                {"action": "delete", "id": "missing"}], BUDGET)
    assert lines[0].startswith("stored: ") and lines[1] == f"deleted: {keep}" and lines[2] == "not found: missing"
    assert lines[-1] == f"\nBudget: 7/{BUDGET} chars ({BUDGET - 7} remaining)"
    before = db.execute("SELECT count(*) FROM memory_conclusions").fetchone()[0]
    with pytest.raises(ValueError, match="Unknown action: nope"):
        memstore.batch(db, [{"action": "store", "content": "rolled back"}, {"action": "nope"}], BUDGET)
    assert db.execute("SELECT count(*) FROM memory_conclusions").fetchone()[0] == before


@pytest.mark.parametrize("ops,message", [
    ([], "operations array is required"),
    ([{"action": "delete", "id": "x"}] * 51, "max 50 operations per batch"),
    ([{"action": "store", "content": "  "}], "content is required for store"),
    ([{"action": "delete"}], "id is required for delete"),
])
def test_batch_errors(db, ops, message):
    with pytest.raises(ValueError, match=message):
        memstore.batch(db, ops, BUDGET)


def test_user_model_prefers_tagged_then_recent(db):
    assert memstore.user_model(db) == "No memory yet."
    memstore.store(db, "first fact", ["x"], None, budget_chars=BUDGET)
    assert memstore.user_model(db) == "- first fact"
    memstore.store(db, "Alex likes uv", ["user_model"], None, budget_chars=BUDGET)
    assert memstore.user_model(db) == "Alex likes uv"


def test_user_model_survives_malformed_tags(db):
    db.execute("INSERT INTO memory_conclusions(id, content, tags) VALUES ('bad', 'odd row', 'not json')")
    db.commit()
    assert "odd row" in memstore.user_model(db)


def test_resolve_session_creates_once(db):
    assert memstore.resolve_session(db, None) is None
    first = memstore.resolve_session(db, "claude-session-1")
    assert memstore.resolve_session(db, "claude-session-1") == first
    fid = memstore.store(db, "with session", [], first, budget_chars=BUDGET)
    assert db.execute("SELECT session_id FROM memory_conclusions WHERE id = ?", (fid,)).fetchone()[0] == first


