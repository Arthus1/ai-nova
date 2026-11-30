from nova.store import open_db

TABLES = {"nodes", "links", "nodes_fts", "conversations", "turns", "home_actions"}


def test_creates_schema(tmp_path):
    db = open_db(tmp_path / "sub" / "nova.db")
    names = {r["name"] for r in db.execute("SELECT name FROM sqlite_master")}
    assert TABLES <= names
    assert db.execute("PRAGMA user_version").fetchone()[0] == 9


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
    assert db.execute("PRAGMA user_version").fetchone()[0] == 9
    assert db.execute("SELECT id FROM conversations").fetchone()["id"] == "c1"


def test_v6_runs_keep_attachments(tmp_path):
    db = open_db(tmp_path / "nova.db")
    cols = {r["name"]: r for r in db.execute("PRAGMA table_info(runs)")}
    assert cols["attachments"]["dflt_value"] == "'[]'" and cols["attachments"]["notnull"] == 1
