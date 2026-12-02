from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from nova import runs, schedules
from nova.config import Config, load_config
from nova.store import open_db

LOCAL = datetime.now().astimezone().tzinfo


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=LOCAL)


@pytest.fixture
def setup(tmp_path):
    cfg = Config(data_dir=tmp_path / "data", claude_home=tmp_path / "claude", runs_local_agent="local-agent.py")
    for name in ("memory-observe", "health-check", "skill-lifecycle", "dream"):
        (cfg.claude_home / "skills" / name).mkdir(parents=True)
        (cfg.claude_home / "skills" / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n")
    db = open_db(cfg.db_path)
    return cfg, db


def test_a_fresh_machine_seeds_no_skill_chores(tmp_path):
    cfg = Config(data_dir=tmp_path / "data", claude_home=tmp_path / "claude", runs_local_agent="x")
    db = open_db(cfg.db_path)
    schedules.seed_chores(db, cfg, at("2026-11-17T12:00:00"))
    assert schedules.list_schedules(db) == []


def test_a_chore_is_seeded_when_its_skill_exists(setup, tmp_path):
    cfg, db = setup
    other = Config(data_dir=tmp_path / "d2", claude_home=tmp_path / "c2")
    (other.claude_home / "skills" / "dream").mkdir(parents=True)
    (other.claude_home / "skills" / "dream" / "SKILL.md").write_text("x")
    db2 = open_db(other.db_path)
    schedules.seed_chores(db2, other, at("2026-11-17T12:00:00"))
    assert [s.label for s in schedules.list_schedules(db2)] == ["dream"]


def test_the_local_memory_pass_needs_a_local_agent(setup):
    cfg, db = setup
    schedules.seed_chores(db, replace(cfg, runs_local_agent=None), at("2026-11-17T12:00:00"))
    assert "memory-observe" not in {s.label for s in schedules.list_schedules(db)}


def test_chores_already_seeded_are_kept(setup, tmp_path):
    cfg, db = setup
    schedules.seed_chores(db, cfg, at("2026-11-17T12:00:00"))
    bare = replace(cfg, claude_home=tmp_path / "nothing")
    schedules.seed_chores(db, bare, at("2026-11-17T12:00:00"))
    assert len(schedules.list_schedules(db)) == 4


def test_default_chores(tmp_path):
    cfg = load_config(tmp_path / "missing.toml")
    assert {c["name"]: (c["cron"], c["model"]) for c in cfg.chores} == {
        "memory-observe": ("0 */6 * * *", "local/ollama"),
        "health-check": ("30 9 * * mon", "opencode/deepseek-v4.1-flash-free"),
        "skill-lifecycle": ("0 10 * * mon", "opencode/deepseek-v4.1-flash-free"),
        "dream": ("0 11 1 * *", "opencode/deepseek-v4.1-flash-free"),
    }


def test_chores_from_config_file(tmp_path):
    f = tmp_path / "nova.toml"
    f.write_text('[schedules.backup]\ncron = "50 9 * * *"\nmodel = "haiku"\n')
    names = {c["name"] for c in load_config(f).chores}
    assert names == {"memory-observe", "health-check", "skill-lifecycle", "dream", "backup"}


def test_seed_is_idempotent_and_computes_next(setup):
    cfg, db = setup
    now = at("2026-11-17T12:00:00")
    schedules.seed_chores(db, cfg, now)
    schedules.seed_chores(db, cfg, now)
    rows = {s.label: s for s in schedules.list_schedules(db)}
    assert len(rows) == 4 and rows["health-check"].source == "chore"
    assert rows["health-check"].next_run_at == at("2026-11-23T09:30:00").isoformat()
    assert rows["memory-observe"].next_run_at == at("2026-11-17T18:00:00").isoformat()


def test_firing_queues_a_run_and_moves_on(setup):
    cfg, db = setup
    schedules.seed_chores(db, cfg, at("2026-11-17T12:00:00"))
    fired = schedules.fire_due(db, cfg, at("2026-11-17T18:00:30"))
    assert [f.label for f in fired] == ["memory-observe"]
    s = schedules.get_schedule(db, fired[0].id)
    run = runs.get_run(db, s.last_run_id)
    assert (run.prompt, run.skill, run.model_choice) == ("Run scheduled routine: memory-observe", "memory-observe", "local/ollama")
    assert run.source == "schedule"
    assert s.next_run_at == at("2026-11-18T00:00:00").isoformat()
    assert schedules.fire_due(db, cfg, at("2026-11-17T18:01:00")) == []


def test_three_days_down_fires_once_within_grace(setup):
    cfg, db = setup
    schedules.seed_chores(db, cfg, at("2026-11-14T12:00:00"))
    fired = schedules.fire_due(db, cfg, at("2026-11-17T13:00:00"))
    assert [f.label for f in fired] == ["memory-observe"]     # 12:00 today is within 6 h
    assert len(runs.list_runs(db)) == 1
    s = {x.label: x for x in schedules.list_schedules(db)}
    assert s["memory-observe"].next_run_at == at("2026-11-17T18:00:00").isoformat()
    assert s["health-check"].last_run_id is None             # missed Monday 09:30 by > 6 h: skipped
    assert s["health-check"].next_run_at == at("2026-11-23T09:30:00").isoformat()


def test_one_off_fires_once_then_disables(setup):
    cfg, db = setup
    s = schedules.add_schedule(db, label="tidy", prompt="tidy downloads", run_at=at("2026-11-17T15:00:00"),
                               now=at("2026-11-17T12:00:00"))
    assert s.source == "custom" and s.enabled
    assert [f.id for f in schedules.fire_due(db, cfg, at("2026-11-17T15:00:05"))] == [s.id]
    after = schedules.get_schedule(db, s.id)
    assert not after.enabled and after.next_run_at is None
    assert runs.get_run(db, after.last_run_id).prompt == "tidy downloads"


def test_paused_schedule_does_not_fire(setup):
    cfg, db = setup
    schedules.seed_chores(db, cfg, at("2026-11-17T12:00:00"))
    obs = next(s for s in schedules.list_schedules(db) if s.label == "memory-observe")
    schedules.set_enabled(db, obs.id, False, at("2026-11-17T12:00:00"))
    assert schedules.fire_due(db, cfg, at("2026-11-17T18:00:30")) == []
    schedules.set_enabled(db, obs.id, True, at("2026-11-17T18:30:00"))
    assert schedules.get_schedule(db, obs.id).next_run_at == at("2026-11-18T00:00:00").isoformat()


@pytest.mark.parametrize("cron", ["", "61 * * * *", "* * *", "nonsense"])
def test_invalid_cron_is_refused(setup, cron):
    cfg, db = setup
    with pytest.raises(ValueError):
        schedules.add_schedule(db, label="x", prompt="x", cron=cron, now=at("2026-11-17T12:00:00"))


def test_run_now(setup):
    cfg, db = setup
    schedules.seed_chores(db, cfg, at("2026-11-17T12:00:00"))
    dream = next(s for s in schedules.list_schedules(db) if s.label == "dream")
    run = schedules.run_now(db, dream.id, at("2026-11-17T12:01:00"))
    assert run.skill == "dream" and schedules.get_schedule(db, dream.id).last_run_id == run.id
