"""Scheduled runs: the chores and the owner's own. APScheduler's CronTrigger is used only to compute fire
times; the runner's loop fires what is due."""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass, fields
from datetime import datetime, timedelta

from apscheduler.triggers.cron import CronTrigger

from . import runs, skills
from .config import Config

GRACE = timedelta(hours=6)


@dataclass
class Schedule:
    id: str
    label: str
    skill: str | None
    prompt: str
    cron: str | None
    run_at: str | None
    backend: str
    model: str | None
    enabled: int
    source: str
    last_run_at: str | None
    last_run_id: str | None
    next_run_at: str | None
    created_at: str

    def as_dict(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}


COLUMNS = tuple(f.name for f in fields(Schedule))


def _local(now: datetime) -> datetime:
    return now.astimezone() if now.tzinfo else now.astimezone()


def trigger(cron: str) -> CronTrigger:
    """A cron string in local time. Raises ValueError with the reason when it is not valid."""
    if not cron or len(cron.split()) != 5:
        raise ValueError("a cron schedule has five fields: minute hour day month weekday")
    try:
        return CronTrigger.from_crontab(cron, timezone=datetime.now().astimezone().tzinfo)
    except (ValueError, KeyError) as exc:
        raise ValueError(f"not a valid cron schedule: {exc}") from None


def next_after(cron: str, after: datetime) -> str:
    fire = trigger(cron).get_next_fire_time(None, _local(after) + timedelta(microseconds=1))
    return fire.isoformat()


def _row(row: sqlite3.Row | None) -> Schedule | None:
    return None if row is None else Schedule(**{c: row[c] for c in COLUMNS})


def get_schedule(db: sqlite3.Connection, schedule_id: str) -> Schedule | None:
    return _row(db.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,)).fetchone())


def list_schedules(db: sqlite3.Connection) -> list[Schedule]:
    rows = db.execute("SELECT * FROM schedules ORDER BY source, coalesce(next_run_at, '9999'), label").fetchall()
    return [_row(r) for r in rows]  # type: ignore[misc]


def _update(db: sqlite3.Connection, schedule_id: str, **changes) -> None:
    sets = ", ".join(f"{k} = ?" for k in changes)
    db.execute(f"UPDATE schedules SET {sets} WHERE id = ?", (*changes.values(), schedule_id))
    db.commit()


def seed_chores(db: sqlite3.Connection, cfg: Config, now: datetime) -> None:
    """Make the configured chores exist (id chore:<name>), keeping their history. A new chore is added only
    when its skill is installed (and, for the local memory pass, `[runs] local_agent` is set); chores already
    there are kept."""
    wanted = {f"chore:{c['name']}": c for c in cfg.chores}
    folders = skills.Folders.from_config(cfg)
    for sid, chore in wanted.items():
        existing = get_schedule(db, sid)
        if existing is None:
            if skills.find_skill(folders, chore["skill"]) is None:
                continue
            if chore.get("model") == "local/ollama" and not cfg.runs_local_agent:
                continue
            db.execute(
                "INSERT INTO schedules(id, label, skill, prompt, cron, backend, model, source, next_run_at, created_at) "
                "VALUES (?,?,?,?,?,?,?, 'chore', ?, ?)",
                (sid, chore["name"], chore["skill"], f"Run scheduled routine: {chore['skill']}", chore["cron"],
                 chore.get("backend", "auto"), chore.get("model"), next_after(chore["cron"], now), runs.now_iso()))
        elif (existing.cron, existing.model, existing.skill) != (chore["cron"], chore.get("model"), chore["skill"]):
            _update(db, sid, cron=chore["cron"], model=chore.get("model"), skill=chore["skill"],
                    prompt=f"Run scheduled routine: {chore['skill']}", next_run_at=next_after(chore["cron"], now))
    for row in db.execute("SELECT id FROM schedules WHERE source = 'chore'").fetchall():
        if row["id"] not in wanted:
            db.execute("DELETE FROM schedules WHERE id = ?", (row["id"],))
    db.commit()


def add_schedule(db: sqlite3.Connection, *, label: str, prompt: str, now: datetime, skill: str | None = None,
                 cron: str | None = None, run_at: datetime | None = None, backend: str = "auto",
                 model: str | None = None) -> Schedule:
    if bool(cron) == bool(run_at):
        raise ValueError("give either a cron schedule or a date and time")
    next_run = next_after(cron, now) if cron else _local(run_at).isoformat()  # type: ignore[arg-type]
    sid = f"custom:{uuid.uuid4().hex[:8]}"
    db.execute(
        "INSERT INTO schedules(id, label, skill, prompt, cron, run_at, backend, model, source, next_run_at, created_at) "
        "VALUES (?,?,?,?,?,?,?,?, 'custom', ?, ?)",
        (sid, label, skill, prompt, cron, _local(run_at).isoformat() if run_at else None, backend, model,
         next_run, runs.now_iso()))
    db.commit()
    return get_schedule(db, sid)  # type: ignore[return-value]


def delete_schedule(db: sqlite3.Connection, schedule_id: str) -> bool:
    schedule = get_schedule(db, schedule_id)
    if schedule is None or schedule.source != "custom":
        return False
    db.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,))
    db.commit()
    return True


def set_enabled(db: sqlite3.Connection, schedule_id: str, enabled: bool, now: datetime) -> Schedule | None:
    schedule = get_schedule(db, schedule_id)
    if schedule is None:
        return None
    next_run = next_after(schedule.cron, now) if enabled and schedule.cron else schedule.next_run_at
    _update(db, schedule_id, enabled=1 if enabled else 0, next_run_at=next_run)
    return get_schedule(db, schedule_id)


def _queue(db: sqlite3.Connection, schedule: Schedule, now: datetime) -> runs.Run:
    run = runs.create_run(db, prompt=schedule.prompt, skill=schedule.skill, backend_choice=schedule.backend,
                          model_choice=schedule.model, source="schedule")
    _update(db, schedule.id, last_run_at=_local(now).isoformat(), last_run_id=run.id)
    return run


def run_now(db: sqlite3.Connection, schedule_id: str, now: datetime) -> runs.Run | None:
    schedule = get_schedule(db, schedule_id)
    return None if schedule is None else _queue(db, schedule, now)


def _latest_fire(cron: str, first: datetime, now: datetime, limit: int = 20000) -> datetime:
    """The newest fire time at or before `now`, starting from a missed one."""
    trig = trigger(cron)
    latest = first
    for _ in range(limit):
        following = trig.get_next_fire_time(None, latest + timedelta(microseconds=1))
        if following is None or following > now:
            break
        latest = following
    return latest


def fire_due(db: sqlite3.Connection, cfg: Config, now: datetime, log=lambda msg: None) -> list[Schedule]:
    """Queue a run for every schedule that is due. A miss older than 6 h is skipped, never replayed."""
    now = _local(now)
    fired = []
    for schedule in list_schedules(db):
        if not schedule.enabled or not schedule.next_run_at:
            continue
        due = datetime.fromisoformat(schedule.next_run_at)
        if due > now:
            continue
        if schedule.cron:
            due = _latest_fire(schedule.cron, due, now)  # many misses coalesce into the newest one
        if now - due <= GRACE:
            _queue(db, schedule, now)
            fired.append(schedule)
        else:
            log(f"skipped {schedule.label}: missed {due.isoformat()} by more than {GRACE}")
        if schedule.cron:
            _update(db, schedule.id, next_run_at=next_after(schedule.cron, now))
        else:
            _update(db, schedule.id, enabled=0, next_run_at=None)
    return fired
