import sqlite3

import pytest

from nova.store import open_db

TABLES = {"nodes", "links", "nodes_fts", "conversations", "turns", "home_actions"}


def test_creates_schema(tmp_path):
    db = open_db(tmp_path / "sub" / "nova.db")
    names = {r["name"] for r in db.execute("SELECT name FROM sqlite_master")}
    assert TABLES <= names
    assert db.execute("PRAGMA user_version").fetchone()[0] == 12


def test_reopen_is_idempotent(tmp_path):
    path = tmp_path / "nova.db"
    db = open_db(path)
    db.execute(
        "INSERT INTO nodes(id, kind, grp, title, excerpt, fingerprint) "
        "VALUES ('note:a', 'note', 'g', 'A', 'x', 'f')"
    )
    db.commit()
    db.close()
    db = open_db(path)
    assert db.execute("SELECT title FROM nodes").fetchone()["title"] == "A"


def test_fts5_available(tmp_path):
    db = open_db(tmp_path / "nova.db")
    db.execute(
        "INSERT INTO nodes_fts(title, body, node_id) VALUES ('Voice latency', 'Whisper timing', 'note:a')"
    )
    row = db.execute(
        "SELECT node_id FROM nodes_fts WHERE nodes_fts MATCH '\"latency\"'"
    ).fetchone()
    assert row["node_id"] == "note:a"


def test_schema_v2_from_v1(tmp_path):
    import sqlite3

    from nova.store import SCHEMA

    path = tmp_path / "nova.db"
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    con.execute("PRAGMA user_version=1")
    con.execute("INSERT INTO conversations VALUES ('c1','t','2026','2026')")
    con.commit()
    con.close()
    db = open_db(path)
    names = {r["name"] for r in db.execute("SELECT name FROM sqlite_master")}
    assert {"runs", "run_events", "runner_heartbeat"} <= names
    assert db.execute("PRAGMA user_version").fetchone()[0] == 12
    assert db.execute("SELECT id FROM conversations").fetchone()["id"] == "c1"


def test_v6_runs_keep_attachments(tmp_path):
    db = open_db(tmp_path / "nova.db")
    cols = {r["name"]: r for r in db.execute("PRAGMA table_info(runs)")}
    assert cols["attachments"]["dflt_value"] == "'[]'" and cols["attachments"]["notnull"] == 1


def test_v10_sorts_existing_runs_by_who_started_them(tmp_path):
    import sqlite3

    from nova.store import MIGRATIONS

    path = tmp_path / "nova.db"
    con = sqlite3.connect(path)
    for step in range(1, 10):
        con.executescript(MIGRATIONS[step])
    con.execute("PRAGMA user_version=9")
    con.execute("INSERT INTO schedules(id, label, prompt, skill, created_at) VALUES ('s1','mine','water the plants',NULL,'x')")
    rows = [("r-000001", "Run scheduled routine: dream", "dream", None), ("r-000002", "water the plants", None, None),
            ("r-000003", "Review session abc.\nTranscript: /x", "self-improvement-review", None),
            ("r-000004", "## Local pre-pass digest\n\n…", "memory-consolidate", None),
            ("r-000005", "Reply with the single word ready.", None, None),
            ("r-000006", "Run `sleep 120` in the shell, then say done.", None, None),
            ("r-000007", "fix the login test", None, None), ("r-000008", "water the plants", None, "r-000002")]
    for rid, prompt, skill, parent in rows:
        con.execute("INSERT INTO runs(id, prompt, skill, parent_run_id, queued_at) VALUES (?,?,?,?,'x')",
                    (rid, prompt, skill, parent))
    con.commit()
    con.close()
    db = open_db(path)
    got = dict(db.execute("SELECT id, source FROM runs").fetchall())
    assert got == {"r-000001": "schedule", "r-000002": "schedule", "r-000003": "review", "r-000004": "script",
                   "r-000005": "check", "r-000006": "check", "r-000007": "you", "r-000008": "schedule"}


def test_v11_tags_preflights_own_conversations(tmp_path):
    import sqlite3

    from nova.store import MIGRATIONS

    path = tmp_path / "nova.db"
    con = sqlite3.connect(path)
    for step in range(1, 11):
        con.executescript(MIGRATIONS[step])
    con.execute("PRAGMA user_version=10")
    talks = {"c1": ["good morning"], "c2": ["What do we know about nova?"],
             "c3": ["remember that NOVA preflight marker ab12 is a temporary test fact", "what is the preflight marker ab12?"],
             "c4": ["good morning", "what should I cook tonight"],  # the owner went on talking: theirs
             "c5": ["turn off the kitchen light"], "c6": [],
             "c7": ["what do we know about my garden?"]}  # not preflight's wording: case counts
    for cid, questions in talks.items():
        con.execute("INSERT INTO conversations VALUES (?, 't', 'x', 'x')", (cid,))
        for q in questions:
            con.execute("INSERT INTO turns(conversation_id, route, question, status, created_at) VALUES (?, 'chat', ?, 'ok', 'x')",
                        (cid, q))
    con.commit()
    con.close()
    got = dict(open_db(path).execute("SELECT id, source FROM conversations").fetchall())
    assert got == {"c1": "check", "c2": "check", "c3": "check", "c4": "you", "c5": "you", "c6": "you", "c7": "you"}


def test_a_failing_step_changes_nothing_and_the_next_start_retries(tmp_path, monkeypatch):
    from nova import store

    path = tmp_path / "nova.db"
    store.open_db(path).close()
    monkeypatch.setattr(store, "SCHEMA_VERSION", store.SCHEMA_VERSION + 1)
    monkeypatch.setitem(store.MIGRATIONS, store.SCHEMA_VERSION, "ALTER TABLE runs ADD COLUMN extra TEXT;\nSELECT * FROM nowhere;\n")
    with pytest.raises(Exception):
        store.open_db(path)
    con = sqlite3.connect(path)
    assert con.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION - 1
    assert "extra" not in {row[1] for row in con.execute("PRAGMA table_info(runs)")}  # the ALTER was rolled back
    con.close()
    monkeypatch.setitem(store.MIGRATIONS, store.SCHEMA_VERSION, "ALTER TABLE runs ADD COLUMN extra TEXT;\n")
    assert store.open_db(path).execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION


def test_a_step_another_process_already_did_is_skipped(tmp_path):
    from nova import store

    path = tmp_path / "nova.db"
    db = store.open_db(path)
    store._migrate(db, store.SCHEMA_VERSION)  # as if the runner lost the race: no "duplicate column" error
    assert db.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
