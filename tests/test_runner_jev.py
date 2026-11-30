"""Jev in the runner: where a run starts, the fallback model, Claude's limit, and the supervisor.
A fake Jev answers; nothing here calls TypeSafe."""
import asyncio
import time
from dataclasses import replace

from nova import jev, runs
from nova.jev import Alert, LaneDecision

from test_runner import agents, cfg, claude_lines, db, make_runner, opencode_lines, run_one, until  # noqa: F401


class FakeJev:
    def __init__(self, decision=None, alerts=(), fail=False):
        self.decision, self.alerts, self.fail = decision, list(alerts), fail
        self.lanes, self.watches = [], []

    async def lane(self, run):
        self.lanes.append(run.id)
        if self.fail:
            raise RuntimeError("jev broke")
        return self.decision

    async def watch(self, run, recent, minutes, model):
        self.watches.append((run.id, recent, model))
        return list(self.alerts)


def notes(db, run_id):
    return [e["data"] for e in runs.events_after(db, run_id, 0) if e["kind"] == "note"]


def model_flag(call):
    argv = call["argv"]
    return argv[argv.index("--model") + 1] if "--model" in argv else None


async def test_a_hard_task_starts_on_claude_sonnet(cfg, db, agents):
    agents.script("claude", {"lines": claude_lines()})
    run = runs.create_run(db, prompt="Redesign the run queue")
    await run_one(cfg, db, jev=FakeJev(LaneDecision("high", 0.82, "sonnet", None)))
    done = runs.get_run(db, run.id)
    assert (done.status, done.backend, done.model) == ("finished", "claude", "sonnet")
    assert done.model_choice is None  # a Restart asks Jev again
    assert model_flag(agents.calls()[0]) == "sonnet"
    first = notes(db, run.id)[0]
    assert first["jev"] == "high" and first["text"] == "Jev: a hard task (0.82), so it started on Claude sonnet."


async def test_claude_at_its_limit_keeps_a_hard_task_on_opencode(cfg, db, agents):
    agents.script("opencode", {"lines": opencode_lines()})
    (cfg.data_dir).mkdir(parents=True, exist_ok=True)
    (cfg.data_dir / "claude-limit-until").write_text(str(int(time.time()) + 3600))
    run = runs.create_run(db, prompt="Redesign the run queue")
    await run_one(cfg, db, jev=FakeJev(LaneDecision("escalate", 0.9, "opus", None)))
    done = runs.get_run(db, run.id)
    assert (done.status, done.backend) == ("finished", "opencode")
    assert "Claude is at its usage limit until" in notes(db, run.id)[0]["text"]


async def test_leaning_hard_falls_back_to_sonnet(cfg, db, agents):
    agents.script("opencode", {"lines": [], "stderr": "boom", "exit": 1})
    agents.script("claude", {"lines": claude_lines()})
    run = runs.create_run(db, prompt="Fix the flaky test")
    await run_one(cfg, db, jev=FakeJev(LaneDecision("medium", 0.5, None, "sonnet")))
    done = runs.get_run(db, run.id)
    assert (done.backend, done.fallback_from, done.model) == ("claude", "opencode", "sonnet")
    assert model_flag(agents.calls()[1]) == "sonnet"
    assert "if it falls back to Claude, sonnet" in notes(db, run.id)[0]["text"]


async def test_no_opinion_or_a_broken_jev_changes_nothing(cfg, db, agents):
    agents.script("opencode", {"lines": opencode_lines()})
    quiet = runs.create_run(db, prompt="x")
    await run_one(cfg, db, jev=FakeJev(None))
    broken = runs.create_run(db, prompt="y")
    await run_one(cfg, db, jev=FakeJev(fail=True))
    for run_id in (quiet.id, broken.id):
        done = runs.get_run(db, run_id)
        assert (done.status, done.backend) == ("finished", "opencode") and notes(db, run_id) == []


async def test_an_easy_task_says_so_and_stays_on_opencode(cfg, db, agents):
    agents.script("opencode", {"lines": opencode_lines()})
    run = runs.create_run(db, prompt="fix the typo")
    await run_one(cfg, db, jev=FakeJev(LaneDecision("small", 0.93, None, None)))
    assert runs.get_run(db, run.id).backend == "opencode"
    assert notes(db, run.id)[0]["text"] == "Jev: an easy task (0.93), free opencode as usual."


async def test_a_claude_limit_is_recorded(cfg, db, agents):
    agents.script("claude", {"lines": claude_lines(error="You've hit your 5-hour limit · resets 3pm"), "exit": 1})
    agents.script("opencode", {"lines": opencode_lines()})
    runs.create_run(db, prompt="x", model_choice="haiku")
    await run_one(cfg, db)
    assert jev.claude_limited(cfg) is not None


async def test_the_supervisor_alerts_once_and_never_acts(cfg, db, agents):
    lines = opencode_lines(text="Should I delete the branch? Please confirm.")
    more = [{"type": "text", "sessionID": "ses_abc", "part": {"text": f"still waiting {i}"}} for i in range(4)]
    agents.script("opencode", {"lines": lines[:2] + more + lines[2:], "sleep": 0.3})
    fake = FakeJev(None, [Alert("needs_you", "is waiting for you")])
    told = []
    runner = make_runner(replace(cfg, jev_supervise_every_s=0.3), jev=fake, notify=lambda title, body: told.append(body))
    run = runs.create_run(db, prompt="tidy branches")
    task = asyncio.create_task(runner.run_forever())
    try:
        await until(lambda: runs.get_run(db, run.id).status in runs.FINAL)
    finally:
        runner.request_stop()
        runner.request_stop()
        await asyncio.wait_for(task, 10)
    done = runs.get_run(db, run.id)
    assert done.status == "finished"  # the supervisor never stops a run
    assert len(fake.watches) >= 2
    alerts = [n for n in notes(db, run.id) if n.get("alert")]
    assert len(alerts) == 1 and alerts[0]["jev"] == "needs_you"
    assert alerts[0]["text"] == "Jev: this run is waiting for you."
    assert len(told) == 1 and run.id in told[0]
    recent = fake.watches[-1][1]
    assert "Should I delete the branch" in recent
