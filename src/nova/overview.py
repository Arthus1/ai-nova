"""The numbers on the Overview room: NOVA's runs, chat, memory."""

from __future__ import annotations

import json
import sqlite3
import statistics
from collections import Counter
from datetime import datetime, timedelta, timezone

from . import memstore, runs
from .config import Config
from .sources import facts_path, open_facts

WINDOW_DAYS = 30
CHART_DAYS = 14
RECENT = 12
TOP = 8
LOCAL_PREFIXES = ("qwen", "gemma", "llama", "mistral", "phi", "deepseek-r", "ollama")


def _time(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _nova_runs(db: sqlite3.Connection) -> list[dict]:
    return [{"id": r.id, "where": "nova", "skill": r.skill or "ad-hoc", "title": r.skill or r.prompt,
             "status": r.status, "backend": r.backend or r.backend_choice, "started": r.started_at or r.queued_at,
             "finished": r.finished_at, "cost": r.cost_usd, "session": r.session_id}
            for r in runs.list_runs(db, limit=5000)]


def _chat(db: sqlite3.Connection, since: datetime) -> dict:
    rows = db.execute("SELECT timings, model FROM turns WHERE route IN ('chat', 'smalltalk') AND status = 'ok' "
                      "AND created_at >= ?", (since.strftime("%Y-%m-%d %H:%M:%S"),)).fetchall()
    firsts, local, cloud = [], 0, 0
    for row in rows:
        try:
            first = json.loads(row["timings"]).get("first_token_ms")
        except ValueError:
            first = None
        if isinstance(first, (int, float)) and first > 0:
            firsts.append(first)
        model = (row["model"] or "").lower()
        if model.startswith("claude") or model in ("haiku", "sonnet", "opus", "fable"):
            cloud += 1
        else:
            local += 1
    return {"answers": len(rows), "median_first_word_ms": int(statistics.median(firsts)) if firsts else None,
            "local": local, "cloud": cloud}


def _memory(cfg: Config) -> dict:
    path = facts_path(cfg)
    facts = used = 0
    if path.is_file():
        try:
            con = open_facts(path)
            try:
                facts = con.execute(
                    "SELECT count(*) FROM memory_conclusions mc WHERE NOT EXISTS (SELECT 1 FROM json_each("
                    "CASE WHEN json_valid(mc.tags) THEN mc.tags ELSE '[]' END) "
                    "WHERE value IN ('consolidated', 'user_model'))").fetchone()[0]
                used = memstore.budget(con, cfg.memory_budget_chars)["totalChars"]
            finally:
                con.close()
        except sqlite3.Error:
            pass
    return {"facts": facts, "budget_used": used, "budget": cfg.memory_budget_chars}


def overview(cfg: Config, db: sqlite3.Connection, now_iso: str | None = None) -> dict:
    now = _time(now_iso) if now_iso else datetime.now(timezone.utc)
    since = now - timedelta(days=WINDOW_DAYS)
    every = _nova_runs(db)
    recent_window = [r for r in every if (_time(r["started"]) or now) >= since]

    durations = []
    for r in recent_window:
        start, end = _time(r["started"]), _time(r["finished"])
        if start and end and end >= start:
            durations.append((end - start).total_seconds())
    finished = sum(1 for r in recent_window if r["status"] == "finished")
    errors = sum(1 for r in recent_window if r["status"] == "error")
    tiles = {
        "total_runs": len(recent_window),
        "active": sum(1 for r in every if r["status"] in ("running", "cancelling", "queued")),
        "finished": finished,
        "errors": errors,
        "avg_duration_s": sum(durations) / len(durations) if durations else None,
        "compute_s": sum(durations),
        "cost_usd": sum(r["cost"] or 0 for r in recent_window),
    }

    days = [(now - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(CHART_DAYS - 1, -1, -1)]
    daily = {d: {"day": d, "nova": 0} for d in days}
    for r in every:
        start = _time(r["started"])
        if start and start.strftime("%Y-%m-%d") in daily:
            daily[start.strftime("%Y-%m-%d")][r["where"]] += 1

    ordered = sorted(every, key=lambda r: _time(r["started"]) or since, reverse=True)
    recent = [{k: r[k] for k in ("id", "where", "title", "status", "backend", "started", "finished", "cost")}
              for r in ordered[:RECENT]]
    top = Counter((r["skill"], r["where"]) for r in recent_window)
    skills: Counter = Counter()
    where: dict[str, set] = {}
    for (skill, place), count in top.items():
        skills[skill] += count
        where.setdefault(skill, set()).add(place)
    top_skills = [{"skill": s, "runs": n, "where": sorted(where[s])} for s, n in skills.most_common(TOP)]

    sessions = {r["session"]: r["where"] for r in every if r["session"]}
    return {
        "generated_at": now.isoformat(),
        "sources": {"nova": True},
        "tiles": tiles,
        "daily": list(daily.values()),
        "recent": recent,
        "top_skills": top_skills,
        "chat": _chat(db, since),
        "memory": _memory(cfg),
        "session_sources": sessions,
    }
