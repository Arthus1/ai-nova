"""MEMORY_DB / MEMORY_URL: where the scripts find memory (NOVA after `nova memory cutover`).

Defaults must stay exactly what the scripts did before these settings existed.
All databases here are throwaway files in a temp folder.
"""
import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import nova_client  # noqa: E402
import nova_settings  # noqa: E402
import jev_turn  # noqa: E402
import jevlib  # noqa: E402

_spec = importlib.util.spec_from_file_location("local_memory_agent", HERE / "local_memory_agent.py")
lma = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lma)

MEMORY_SCHEMA = """
CREATE TABLE memory_sessions (id TEXT PRIMARY KEY, cursor_session_id TEXT, last_offset INTEGER DEFAULT 0,
  created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '');
CREATE TABLE memory_conclusions (id TEXT PRIMARY KEY, session_id TEXT, content TEXT NOT NULL,
  tags TEXT NOT NULL DEFAULT '[]', embedding BLOB, created_at TEXT DEFAULT '', updated_at TEXT DEFAULT '');
CREATE VIRTUAL TABLE memory_fts USING fts5(content, content_type, source_id, tokenize='porter ascii');
"""
RUNS_SCHEMA = """
CREATE TABLE runs (id TEXT PRIMARY KEY, prompt TEXT, skill TEXT, status TEXT, session_id TEXT, parent_run_id TEXT,
  output TEXT, finished_at TEXT);
"""


@pytest.fixture
def data(tmp_path, monkeypatch):
    """NOVA's data folder for this test: memory.db and nova.db live there."""
    folder = tmp_path / "data"
    folder.mkdir()
    monkeypatch.setenv("NOVA_DATA_DIR", str(folder))
    monkeypatch.delenv("MEMORY_DB", raising=False)
    return folder


def fact(db_path: Path, fid: str, content: str, tags: str = "[]") -> None:
    con = sqlite3.connect(db_path)
    con.execute("INSERT INTO memory_conclusions (id, content, tags) VALUES (?, ?, ?)", (fid, content, tags))
    con.execute("INSERT INTO memory_fts (content, content_type, source_id) VALUES (?, 'conclusion', ?)", (content, fid))
    con.commit()
    con.close()


def make_db(path: Path, *schemas: str) -> Path:
    con = sqlite3.connect(path)
    for schema in schemas:
        con.executescript(schema)
    con.close()
    return path


def test_memory_lives_in_novas_data_folder(data):
    assert nova_settings.memory_db() == data / "memory.db" and jev_turn._db_path() == data / "memory.db"


def test_memory_db_overrides(data, monkeypatch, tmp_path):
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "m.db"))
    assert jev_turn._db_path() == tmp_path / "m.db"


def test_the_client_calls_nova_with_its_token(data, monkeypatch):
    (data / "secret").write_text("t0ken\n")
    monkeypatch.setenv("NOVA_URL", "http://127.0.0.1:4799")
    seen = []

    class Answer:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"results": [], "id": "x", "user_model": ""}'

    def urlopen(request, timeout):
        seen.append((request.full_url, request.get_header("X-nova-token")))
        return Answer()

    monkeypatch.setattr(nova_client.urllib.request, "urlopen", urlopen)
    nova_client.memory_search("q")
    nova_client.memory_store("c")
    nova_client.memory_get_user_model()
    assert all(url.startswith("http://127.0.0.1:4799/api/memory/") and token == "t0ken" for url, token in seen)
    assert len(seen) == 3


def test_jev_turn_reads_facts_from_memory_db(data):
    mem = make_db(data / "memory.db", MEMORY_SCHEMA)
    fact(mem, "f1", "The flux capacitor needs 1.21 gigawatts")
    assert [c[0] for c in jev_turn.candidates("how many gigawatts for the flux capacitor")] == ["f1"]


# -- the memory pass: facts in memory.db, runs in nova.db ------------------------------

def setup_pass(data):
    nova = make_db(data / "nova.db", RUNS_SCHEMA)
    mem = make_db(data / "memory.db", MEMORY_SCHEMA)
    con = sqlite3.connect(nova)
    for rid in ("r1", "r2"):
        con.execute("INSERT INTO runs VALUES (?, '', 'ad-hoc', 'finished', NULL, NULL, ?, "
                    "strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))", (rid, "x" * 300))
    con.execute("INSERT INTO runs VALUES ('child', '', 'ad-hoc', 'finished', 's9', 'r1', ?, "
                "strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))", ("x" * 300,))
    con.commit()
    con.close()
    fact(mem, "c1", "Run consolidated: r1", '["consolidated"]')
    fact(mem, "f2", "a real fact of thirty characters", '["tool"]')
    return nova, mem


def test_memory_pass_reads_novas_runs_and_memory(data, monkeypatch):
    setup_pass(data)
    with lma.db() as con:
        assert [r[0] for r in lma.unconsolidated_runs(con, 10)] == ["r2"]  # r1 consolidated, child skipped
        assert lma.runner_session_ids(con) == {"s9"}
    monkeypatch.setenv("MEMORY_BUDGET_CHARS", "1000")
    assert lma.memory_usage() == (len("a real fact of thirty characters"), 1000)


def test_memory_pass_opens_both_files_read_only(data):
    setup_pass(data)
    with lma.db() as con:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("UPDATE nova.runs SET status = 'x'")
        with pytest.raises(sqlite3.OperationalError):
            con.execute("UPDATE memory_conclusions SET content = 'x'")
