"""The run queue in nova.db, shared by the web core (which queues) and the runner (which runs)."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import time
from dataclasses import dataclass, fields
from datetime import datetime, timezone

STATUSES = ("queued", "running", "cancelling", "finished", "error", "cancelled")
FINAL = {"finished", "error", "cancelled"}
ACTIVE = ("running", "cancelling", "queued")


@dataclass
class Run:
    id: str
    prompt: str
    skill: str | None
    mode: str
    backend_choice: str
    model_choice: str | None
    backend: str | None
    model: str | None
    status: str
    session_id: str | None
    parent_run_id: str | None
    conversation_id: str | None
    workspace: str | None
    output: str
    error: str | None
    cost_usd: float | None
    input_tokens: int
    output_tokens: int
    turns: int
    tool_count: int
    fallback_from: str | None
    queued_at: str
    started_at: str | None
    finished_at: str | None
    runner_pid: int | None
    agent_pid: int | None
    attachments: str = "[]"  # JSON list of uploads.save() results
    change_id: str | None = None  # the project change this run works on (projects.py)

    def as_dict(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    def attachment_list(self) -> list[dict]:
        try:
            found = json.loads(self.attachments or "[]")
        except ValueError:
            return []
        return found if isinstance(found, list) else []


COLUMNS = tuple(f.name for f in fields(Run))


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _run(row: sqlite3.Row | None) -> Run | None:
    return None if row is None else Run(**{name: row[name] for name in COLUMNS})


def new_run_id() -> str:
    return f"r-{secrets.token_hex(3)}"


def create_run(db: sqlite3.Connection, *, prompt: str, skill: str | None = None,
               mode: str = "agent", backend_choice: str = "auto", model_choice: str | None = None,
               workspace: str | None = None, parent_run_id: str | None = None,
               session_id: str | None = None, conversation_id: str | None = None,
               attachments: list[dict] | None = None, change_id: str | None = None,
               run_id: str | None = None) -> Run:
    """`run_id` is given when something else must carry the same id (a project change)."""
    for _ in range(1 if run_id else 20):
        run_id = run_id or new_run_id()
        try:
            db.execute(
                "INSERT INTO runs(id, prompt, skill, mode, backend_choice, model_choice, workspace, "
                "parent_run_id, session_id, conversation_id, queued_at, attachments, change_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, prompt, skill, mode, backend_choice, model_choice, workspace,
                 parent_run_id, session_id, conversation_id, now_iso(), json.dumps(attachments or []), change_id),
            )
            db.commit()
            return get_run(db, run_id)  # type: ignore[return-value]
        except sqlite3.IntegrityError:
            continue  # the id was taken; 16.7 million ids make this rare
    raise RuntimeError("could not find a free run id")


def get_run(db: sqlite3.Connection, run_id: str) -> Run | None:
    return _run(db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone())


def list_runs(db: sqlite3.Connection, limit: int = 100) -> list[Run]:
    rows = db.execute(
        "SELECT * FROM runs ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'cancelling' THEN 0 "
        "WHEN 'queued' THEN 1 ELSE 2 END, queued_at DESC, rowid DESC LIMIT ?", (limit,),
    ).fetchall()
    return [_run(row) for row in rows]  # type: ignore[misc]


def claim_next(db: sqlite3.Connection, runner_pid: int) -> Run | None:
    """Move the oldest queued run to running. Safe with several connections at once."""
    db.execute("BEGIN IMMEDIATE")
    try:
        row = db.execute(
            "UPDATE runs SET status = 'running', started_at = ?, runner_pid = ? WHERE id = ("
            "SELECT id FROM runs WHERE status = 'queued' ORDER BY queued_at, rowid LIMIT 1) "
            "RETURNING *",
            (now_iso(), runner_pid),
        ).fetchone()
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return _run(row)


def update_run(db: sqlite3.Connection, run_id: str, **changes) -> None:
    unknown = set(changes) - set(COLUMNS)
    if unknown or "id" in changes:
        raise ValueError(f"not run fields: {sorted(unknown | ({'id'} & set(changes)))}")
    if not changes:
        return
    assignments = ", ".join(f"{name} = ?" for name in changes)
    db.execute(f"UPDATE runs SET {assignments} WHERE id = ?", (*changes.values(), run_id))
    db.commit()


def append_event(db: sqlite3.Connection, run_id: str, kind: str, data: dict) -> int:
    db.execute("BEGIN IMMEDIATE")
    try:
        seq = db.execute("SELECT coalesce(max(seq), 0) + 1 FROM run_events WHERE run_id = ?",
                         (run_id,)).fetchone()[0]
        db.execute("INSERT INTO run_events(run_id, seq, at, kind, data) VALUES (?,?,?,?,?)",
                   (run_id, seq, now_iso(), kind, json.dumps(data)))
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return seq


def events_after(db: sqlite3.Connection, run_id: str, after: int) -> list[dict]:
    rows = db.execute("SELECT seq, at, kind, data FROM run_events WHERE run_id = ? AND seq > ? "
                      "ORDER BY seq", (run_id, after)).fetchall()
    return [{"seq": r["seq"], "at": r["at"], "kind": r["kind"], "data": json.loads(r["data"])}
            for r in rows]


def alerts(db: sqlite3.Connection, run_ids: list[str] | None = None) -> dict[str, list[dict]]:
    """Jev's alerts per run (notes marked as alerts), oldest first."""
    rows = db.execute("SELECT run_id, data FROM run_events WHERE kind = 'note' AND data LIKE '%\"alert\": true%' "
                      "ORDER BY run_id, seq").fetchall()
    found: dict[str, list[dict]] = {}
    for row in rows:
        if run_ids is not None and row["run_id"] not in run_ids:
            continue
        data = json.loads(row["data"])
        if data.get("alert"):
            found.setdefault(row["run_id"], []).append({"kind": data.get("jev"), "text": data.get("text")})
    return found


def write_heartbeat(db: sqlite3.Connection, pid: int, slots_in_use: int, info: dict) -> None:
    db.execute("INSERT INTO runner_heartbeat(id, pid, at, slots_in_use, info) VALUES (1,?,?,?,?) "
               "ON CONFLICT(id) DO UPDATE SET pid = excluded.pid, at = excluded.at, "
               "slots_in_use = excluded.slots_in_use, info = excluded.info",
               (pid, time.time(), slots_in_use, json.dumps(info)))
    db.commit()


def read_heartbeat(db: sqlite3.Connection) -> dict | None:
    row = db.execute("SELECT pid, at, slots_in_use, info FROM runner_heartbeat WHERE id = 1").fetchone()
    if row is None:
        return None
    return {"pid": row["pid"], "at": row["at"], "slots_in_use": row["slots_in_use"],
            "info": json.loads(row["info"]), "age_s": max(0.0, time.time() - row["at"])}


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


RUNNER_DOWN = "NOVA's runner is not running. Start it with: uv run nova runner"
HEARTBEAT_MAX_AGE_S = 10.0


def runner_alive(db: sqlite3.Connection) -> bool:
    beat = read_heartbeat(db)
    return beat is not None and beat["age_s"] < HEARTBEAT_MAX_AGE_S


def request_stop(db: sqlite3.Connection, run_id: str) -> Run | None:
    """Stop a run without racing the runner: each step only applies to the state it expects."""
    db.execute("BEGIN IMMEDIATE")
    try:
        # a queued run never started: it is simply cancelled (unless the runner just claimed it)
        db.execute("UPDATE runs SET status = 'cancelled', finished_at = ? WHERE id = ? AND status = 'queued'",
                   (now_iso(), run_id))
        db.execute("UPDATE runs SET status = 'cancelling' WHERE id = ? AND status = 'running'", (run_id,))
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return get_run(db, run_id)
