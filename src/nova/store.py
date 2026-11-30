"""nova.db: the derived index plus NOVA's own conversations."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 9

SCHEMA = """
CREATE TABLE nodes(
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,           -- note | fact | skill | hub
  grp TEXT NOT NULL,
  title TEXT NOT NULL,
  excerpt TEXT NOT NULL,
  path TEXT,
  fingerprint TEXT NOT NULL
);
CREATE TABLE links(
  source TEXT NOT NULL,
  target TEXT NOT NULL,
  PRIMARY KEY(source, target)
);
CREATE VIRTUAL TABLE nodes_fts USING fts5(
  title, body, node_id UNINDEXED,
  tokenize='porter unicode61 remove_diacritics 2'
);
CREATE TABLE conversations(
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE turns(
  id INTEGER PRIMARY KEY,
  conversation_id TEXT NOT NULL REFERENCES conversations(id),
  route TEXT NOT NULL,
  question TEXT NOT NULL,
  answer TEXT NOT NULL DEFAULT '',
  sources TEXT NOT NULL DEFAULT '[]',
  timings TEXT NOT NULL DEFAULT '{}',
  model TEXT,
  status TEXT NOT NULL,         -- ok | error | cancelled
  created_at TEXT NOT NULL
);
CREATE INDEX idx_turns_conversation ON turns(conversation_id, id);
"""


SCHEMA_V2 = """
CREATE TABLE runs(
  id TEXT PRIMARY KEY,
  prompt TEXT NOT NULL,
  skill TEXT,
  mode TEXT NOT NULL DEFAULT 'agent',            -- agent | ask
  backend_choice TEXT NOT NULL DEFAULT 'auto',   -- auto | claude | opencode | ollama
  model_choice TEXT,
  backend TEXT,
  model TEXT,
  status TEXT NOT NULL DEFAULT 'queued',
  session_id TEXT,
  parent_run_id TEXT,
  conversation_id TEXT,
  workspace TEXT,
  output TEXT NOT NULL DEFAULT '',
  error TEXT,
  cost_usd REAL,
  input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  turns INTEGER NOT NULL DEFAULT 0,
  tool_count INTEGER NOT NULL DEFAULT 0,
  fallback_from TEXT,
  queued_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT,
  runner_pid INTEGER,
  agent_pid INTEGER
);
CREATE INDEX idx_runs_status ON runs(status, queued_at);
CREATE TABLE run_events(
  run_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  at TEXT NOT NULL,
  kind TEXT NOT NULL,                            -- text | tool_start | tool_end | turn | note
  data TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY(run_id, seq)
);
CREATE TABLE runner_heartbeat(
  id INTEGER PRIMARY KEY CHECK (id = 1),
  pid INTEGER NOT NULL,
  at REAL NOT NULL,
  slots_in_use INTEGER NOT NULL,
  info TEXT NOT NULL DEFAULT '{}'
);
"""

SCHEMA_V3 = """
CREATE TABLE schedules(
  id TEXT PRIMARY KEY,
  label TEXT NOT NULL,
  skill TEXT,
  prompt TEXT NOT NULL,
  cron TEXT,
  run_at TEXT,
  backend TEXT NOT NULL DEFAULT 'auto',
  model TEXT,
  enabled INTEGER NOT NULL DEFAULT 1,
  source TEXT NOT NULL DEFAULT 'custom',          -- chore | custom
  last_run_at TEXT,
  last_run_id TEXT,
  next_run_at TEXT,
  created_at TEXT NOT NULL
);
"""

SCHEMA_V4 = """
-- skills (Phase 4b): trust and usage
CREATE TABLE skill_trust(skill_key TEXT PRIMARY KEY, trusted_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')));
CREATE TABLE skill_usage(
  skill_name TEXT PRIMARY KEY,
  view_count INTEGER NOT NULL DEFAULT 0,
  use_count INTEGER NOT NULL DEFAULT 0,
  patch_count INTEGER NOT NULL DEFAULT 0,
  last_viewed_at TEXT,
  last_used_at TEXT,
  last_patched_at TEXT,
  provenance TEXT NOT NULL DEFAULT 'user',
  pinned INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
  absorbed_into TEXT
);
CREATE TABLE skill_rejections(name TEXT NOT NULL, skill_path TEXT NOT NULL, reason TEXT NOT NULL, rejected_at TEXT NOT NULL);
"""

SCHEMA_V5 = """
-- home (Phase 5): every device action, allowed or refused
CREATE TABLE home_actions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  actor TEXT NOT NULL,
  run_id TEXT,
  entity_id TEXT NOT NULL,
  service TEXT NOT NULL,
  data TEXT,
  ok INTEGER NOT NULL,
  message TEXT
);
"""

SCHEMA_V6 = """
-- files the owner attached to a run (uploads.py), as a JSON list
ALTER TABLE runs ADD COLUMN attachments TEXT NOT NULL DEFAULT '[]';
"""

SCHEMA_V7 = """
-- projects: several git repos worked on as one change (projects.py)
CREATE TABLE projects(id TEXT PRIMARY KEY, name TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '',
  repos TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')));
CREATE TABLE changes(id TEXT PRIMARY KEY, project_id TEXT NOT NULL, folder TEXT NOT NULL,
  in_place INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'open', repos TEXT NOT NULL DEFAULT '{}',
  tests TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  closed_at TEXT);
ALTER TABLE runs ADD COLUMN change_id TEXT;
"""

SCHEMA_V8 = """
-- NOVA Kitchen (kitchen.py): response cache, meal plan, shopping list
CREATE TABLE kitchen_cache(key TEXT PRIMARY KEY, value TEXT NOT NULL, fetched_at REAL NOT NULL);
CREATE TABLE kitchen_plan(id INTEGER PRIMARY KEY, day TEXT NOT NULL, slot TEXT NOT NULL,
  recipe_id INTEGER NOT NULL, name TEXT NOT NULL, image TEXT, servings INTEGER NOT NULL,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')));
CREATE TABLE kitchen_shopping(id INTEGER PRIMARY KEY, item TEXT NOT NULL, amount REAL,
  unit TEXT NOT NULL DEFAULT '', sources TEXT NOT NULL DEFAULT '[]', checked INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')));
"""

SCHEMA_V9 = """
-- NOVA Kitchen shopping list merges one ingredient across recipes and units (kitchenplan.py)
-- a line matches by ingredient_id or by name_key (the normalised name)
ALTER TABLE kitchen_shopping ADD COLUMN ingredient_id INTEGER;
ALTER TABLE kitchen_shopping ADD COLUMN name_key TEXT;
ALTER TABLE kitchen_shopping ADD COLUMN parts TEXT NOT NULL DEFAULT '[]';
CREATE INDEX kitchen_shopping_ingredient ON kitchen_shopping(ingredient_id);
CREATE INDEX kitchen_shopping_name ON kitchen_shopping(name_key);
"""

MIGRATIONS = {1: SCHEMA, 2: SCHEMA_V2, 3: SCHEMA_V3, 4: SCHEMA_V4, 5: SCHEMA_V5, 6: SCHEMA_V6, 7: SCHEMA_V7, 8: SCHEMA_V8,
              9: SCHEMA_V9}


def open_db(path: Path) -> sqlite3.Connection:
    """Open (and on first use create) the database at `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # The core touches the database from the event-loop thread only.
    db = sqlite3.connect(path, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    # several processes (core, runner) share the file: wait for a write lock instead of failing
    db.execute("PRAGMA busy_timeout=5000")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    for target in range(version + 1, SCHEMA_VERSION + 1):
        db.executescript(MIGRATIONS[target])
        db.execute(f"PRAGMA user_version={target}")
        db.commit()
    return db
