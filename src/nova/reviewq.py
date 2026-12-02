"""Self-improvement reviews: the review-queue watcher.

A Claude Code session-end hook writes one JSON signal per finished session into the review
queue. A session with at least 5 tool calls, or with errors, gets a `self-improvement-review` run;
at most 1 an hour and 3 a day (a rate-limited signal waits for the next poll). Short clean sessions
are dropped.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from . import runs, schedules
from .config import FREE_MODEL, Config

REVIEW_SKILL = "self-improvement-review"
MIN_TOOL_CALLS = 5
PER_HOUR = 1
PER_DAY = 3
POLL_S = 30
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def clean(value: object) -> str:
    """Signal fields go into a prompt: no line breaks or other control characters."""
    return re.sub(r" {2,}", " ", _CONTROL.sub(" ", str(value))).strip()


def _since(hours: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _queued_since(db: sqlite3.Connection, hours: int) -> int:
    return db.execute("SELECT count(*) FROM runs WHERE skill = ? AND queued_at >= ?",
                      (REVIEW_SKILL, _since(hours))).fetchone()[0]


def rate_ok(db: sqlite3.Connection) -> bool:
    return _queued_since(db, 1) < PER_HOUR and _queued_since(db, 24) < PER_DAY


def prompt_for(signal: dict, tool_count: int, had_errors: bool) -> str:
    skills = signal.get("skills_used")
    used = [clean(s) for s in skills] if isinstance(skills, list) else []
    return (f"Review session {clean(signal.get('session_id', 'unknown'))}.\n"
            f"Transcript: {clean(signal.get('transcript_path', ''))}\n"
            f"Skills used: {', '.join(used) if used else 'none'}\n"
            f"Tool calls: {tool_count}\n"
            f"Had errors: {had_errors}")


def poll(db: sqlite3.Connection, cfg: Config, log: Callable[[str], None] = lambda msg: None,
         warned: set[str] | None = None) -> list[str]:
    """Look at every waiting signal once. Returns the ids of the runs it queued."""
    if not cfg.review_queue_dir.is_dir():
        return []
    warned = set() if warned is None else warned

    def warn(path, message: str) -> None:
        if str(path) not in warned:
            warned.add(str(path))
            log(message)

    queued: list[str] = []
    paths = sorted(cfg.review_queue_dir.glob("*.json"), key=lambda p: p.lstat().st_mtime)
    for path in paths:
        if path.is_symlink():
            warn(path, f"review queue: ignored a symlink, {path.name}")
            continue
        try:
            signal = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            warn(path, f"review queue: could not read {path.name}: {exc}")
            continue
        if not isinstance(signal, dict):
            warn(path, f"review queue: {path.name} is not a JSON object")
            continue
        try:
            tool_count = int(signal.get("tool_count", 0))
        except (TypeError, ValueError):
            tool_count = 0
        had_errors = signal.get("had_errors") is True
        if tool_count < MIN_TOOL_CALLS and not had_errors:
            path.unlink(missing_ok=True)
            continue
        if not rate_ok(db):
            continue  # kept: the next poll after the limit clears picks it up
        run = runs.create_run(db, prompt=prompt_for(signal, tool_count, had_errors), skill=REVIEW_SKILL,
                              model_choice=FREE_MODEL, source="review")
        path.unlink(missing_ok=True)
        queued.append(run.id)
        log(f"review queue: queued run {run.id} for session {clean(signal.get('session_id', 'unknown'))}")
    return queued
