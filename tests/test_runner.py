import asyncio
import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from nova import runs
from nova.config import Config
from nova.runner import ASK_RULE, RESTART_ERROR, Runner, RunnerBusy, sweep_orphans
from nova.store import open_db

FAKE = Path(__file__).parent / "fake_agent.py"


def claude_lines(text="All done.", session="sess-1", cost=0.02, error=None):
    lines = [
        {"type": "system", "subtype": "init", "session_id": session, "model": "claude-haiku-5-5"},
        {"type": "assistant", "session_id": session, "message": {"id": "m1", "content": [
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]}},
        {"type": "user", "session_id": session, "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "a b", "is_error": False}]}},
        {"type": "assistant", "session_id": session, "message": {"id": "m2", "content": [{"type": "text", "text": text}]}},
    ]
    lines.append({"type": "result", "subtype": "success", "is_error": bool(error), "num_turns": 2,
                  "total_cost_usd": cost, "result": error or text, "session_id": session,
                  "usage": {"input_tokens": 10, "output_tokens": 5}})
    return lines


def opencode_lines(text="Opencode done.", session="ses_abc"):
    return [
        {"type": "step_start", "sessionID": session, "part": {}},
        {"type": "text", "sessionID": session, "part": {"text": text}},
        {"type": "step_finish", "sessionID": session, "part": {"cost": 0, "tokens": {"input": 3, "output": 2}}},
    ]


class Agents:
    """Fake claude and opencode binaries whose behaviour each test scripts."""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.log = tmp / "agent.log"
        self.bins = {}
        for name in ("claude", "opencode", "cursor", "codex"):
            self.script(name, {"lines": []})
            wrapper = tmp / f"fake-{name}"
            wrapper.write_text(
                f"#!/bin/sh\nFAKE_AGENT_SCRIPT={tmp}/{name}.json FAKE_AGENT_LOG={self.log} "
                f"exec {sys.executable} {FAKE} \"$@\"\n")
            wrapper.chmod(0o755)
            self.bins[name] = str(wrapper)

    def script(self, name, script):
        (self.tmp / f"{name}.json").write_text(json.dumps(script))

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]


@pytest.fixture
def agents(tmp_path):
    return Agents(tmp_path)


@pytest.fixture
def cfg(tmp_path, agents):
    ws = tmp_path / "ws"
    ws.mkdir()
    return Config(data_dir=tmp_path / "data", claude_bin=agents.bins["claude"],
                  runs_opencode_bin=agents.bins["opencode"], runs_workspace=ws,
                  cursor_bin=agents.bins["cursor"], codex_bin=agents.bins["codex"])


@pytest.fixture
def db(cfg):
    return open_db(cfg.db_path)


def make_runner(cfg, **kw):
    kw.setdefault("poll_s", 0.05)
    kw.setdefault("stall_s", {"opencode": 0.6, "ollama": 0.6})
    kw.setdefault("kill_grace_s", 0.5)
    kw.setdefault("timeout_s", 30)
    kw.setdefault("list_models", False)
    kw.setdefault("jev", None)  # never the real Jev: it would find the owner's key
    kw.setdefault("notify", lambda title, body: None)
    return Runner(cfg, **kw)


async def until(check, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = check()
        if result:
            return result
        await asyncio.sleep(0.05)
    raise AssertionError("condition not met in time")


async def run_one(cfg, db, **runner_kw):
    """Start a runner, wait for every run to be final, stop it."""
    runner = make_runner(cfg, **runner_kw)
    task = asyncio.create_task(runner.run_forever())
    try:
        await until(lambda: all(r.status in runs.FINAL for r in runs.list_runs(db)))
    finally:
        runner.request_stop()
        runner.request_stop()
        await asyncio.wait_for(task, 10)
    return runner


async def test_runs_to_finished_with_events_and_cost(cfg, db, agents):
    agents.script("claude", {"lines": claude_lines()})
    run = runs.create_run(db, prompt="list files", backend_choice="claude")
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert done.status == "finished" and done.error is None
    assert (done.backend, done.model, done.session_id) == ("claude", "haiku", "sess-1")
    assert done.cost_usd == 0.02 and done.turns == 2 and done.tool_count == 1
    assert done.input_tokens == 10 and done.output_tokens == 5
    assert done.output == "All done." and done.finished_at and done.agent_pid
    kinds = [e["kind"] for e in runs.events_after(db, run.id, 0)]
    assert kinds[:2] == ["tool_start", "tool_end"] and "text" in kinds
    assert (cfg.runs_dir / run.id / "raw.jsonl").read_text().count("\n") == len(claude_lines())


async def test_stdin_is_the_prompt_and_env_and_cwd(cfg, db, agents):
    agents.script("claude", {"lines": claude_lines()})
    run = runs.create_run(db, prompt="--looks-like-a-flag\nsecond line", skill="health-check",
                          backend_choice="claude")
    await run_one(cfg, db)
    call = agents.calls()[0]
    assert call["stdin"] == f"Use the `health-check` skill.\n\n--looks-like-a-flag\nsecond line\n\n{ASK_RULE}"
    assert call["env"]["NOVA_RUN_ID"] == run.id
    assert Path(call["env"]["PROMPT_FILE"]).read_text() == call["stdin"]
    assert call["cwd"] == str(cfg.runs_workspace)


async def test_workspace_of_the_run_wins_and_missing_one_falls_back(cfg, db, agents, tmp_path):
    agents.script("claude", {"lines": claude_lines()})
    other = tmp_path / "other"
    other.mkdir()
    runs.create_run(db, prompt="a", backend_choice="claude", workspace=str(other))
    runs.create_run(db, prompt="b", backend_choice="claude", workspace=str(tmp_path / "missing"))
    await run_one(cfg, db)
    assert sorted(c["cwd"] for c in agents.calls()) == sorted([str(other), str(cfg.runs_workspace)])


async def test_agent_missing_binary_errors(cfg, db):
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    await run_one(replace(cfg, claude_bin="/nonexistent/claude"), db)
    done = runs.get_run(db, run.id)
    assert done.status == "error" and "/nonexistent/claude" in done.error


async def test_exit_without_output_uses_stderr(cfg, db, agents):
    agents.script("claude", {"lines": [], "stderr": "Error: not logged in", "exit": 1})
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert done.status == "error" and "not logged in" in done.error


async def test_exit_with_nothing_at_all(cfg, db, agents):
    agents.script("claude", {"lines": [], "exit": 3})
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    await run_one(cfg, db)
    assert runs.get_run(db, run.id).error == "The agent exited with code 3 and no output."


async def test_auto_opencode_failure_falls_back_to_claude_once(cfg, db, agents):
    agents.script("opencode", {"lines": [{"type": "error", "sessionID": "ses_1",
                                          "error": {"data": {"message": "Free usage limit reached"}}}], "exit": 1})
    agents.script("claude", {"lines": claude_lines()})
    run = runs.create_run(db, prompt="x")
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert (done.status, done.backend, done.fallback_from) == ("finished", "claude", "opencode")
    assert done.session_id == "sess-1"
    notes = [e for e in runs.events_after(db, run.id, 0) if e["kind"] == "note"]
    assert "Free usage limit reached" in notes[0]["data"]["text"]
    assert [c["argv"][0] for c in agents.calls()] == ["run", "-p"]


async def test_empty_opencode_answer_falls_back(cfg, db, agents):
    agents.script("opencode", {"lines": opencode_lines(text="")})
    agents.script("claude", {"lines": claude_lines()})
    run = runs.create_run(db, prompt="x")
    await run_one(cfg, db)
    assert runs.get_run(db, run.id).fallback_from == "opencode"


async def test_explicit_backend_never_falls_back(cfg, db, agents):
    agents.script("opencode", {"lines": [], "stderr": "boom", "exit": 1})
    run = runs.create_run(db, prompt="x", backend_choice="opencode")
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert (done.status, done.fallback_from) == ("error", None) and len(agents.calls()) == 1


async def test_claude_usage_limit_falls_back_to_opencode(cfg, db, agents):
    agents.script("claude", {"lines": claude_lines(error="You've hit your 5-hour limit · resets 3pm"), "exit": 1})
    agents.script("opencode", {"lines": opencode_lines()})
    run = runs.create_run(db, prompt="x", model_choice="haiku")   # auto, but a Claude model
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert (done.status, done.backend, done.fallback_from, done.session_id) == (
        "finished", "opencode", "claude", "ses_abc")
    assert done.output == "Opencode done."


async def test_no_second_fallback(cfg, db, agents):
    agents.script("opencode", {"lines": [], "stderr": "quota", "exit": 1})
    agents.script("claude", {"lines": claude_lines(error="You've hit your weekly limit"), "exit": 1})
    run = runs.create_run(db, prompt="x")
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert done.status == "error" and len(agents.calls()) == 2


async def test_stall_watchdog_stops_silent_opencode(cfg, db, agents):
    agents.script("opencode", {"lines": [], "hang": True})
    run = runs.create_run(db, prompt="x", backend_choice="opencode")
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert done.status == "error"
    assert done.error.startswith("opencode produced no output for 0.6 s")


async def test_stall_watchdog_gives_a_llamacpp_model_the_local_model_limit(cfg, db, agents):
    from dataclasses import replace
    agents.script("opencode", {"lines": [], "hang": True})
    run = runs.create_run(db, prompt="x", backend_choice="opencode", model_choice="llamacpp/qwen4")
    await run_one(replace(cfg, llamacpp_url="http://127.0.0.1:8092"), db, stall_s={"opencode": 30, "ollama": 0.3})
    done = runs.get_run(db, run.id)
    assert done.status == "error"
    assert done.error.startswith("opencode produced no output for 0.3 s (local model too slow or stuck?)")


async def test_stall_watchdog_ignores_claude(cfg, db, agents):
    agents.script("claude", {"lines": [claude_lines()[0]] + claude_lines()[1:], "sleep": 0.3})
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    await run_one(cfg, db, stall_s={"opencode": 0.1, "ollama": 0.1})
    assert runs.get_run(db, run.id).status == "finished"


async def test_timeout(cfg, db, agents):
    agents.script("claude", {"lines": [claude_lines()[0]], "hang": True})
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    await run_one(cfg, db, timeout_s=0.8)
    done = runs.get_run(db, run.id)
    assert done.status == "error" and done.error.startswith("Stopped after")


def subagent_steps(n):
    return [{"type": "assistant", "session_id": "sess-1", "parent_tool_use_id": "a1", "message": {"id": f"s{i}", "content": [
        {"type": "tool_use", "id": f"w{i}", "name": "Write", "input": {"file_path": f"f{i}"}}]}} for i in range(n)]


async def test_a_run_whose_subagent_keeps_working_is_not_timed_out(cfg, db, agents):
    agents.script("claude", {"lines": [claude_lines()[0], *subagent_steps(8), *claude_lines()[1:]], "sleep": 0.2})
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    await run_one(cfg, db, timeout_s=1.0)  # takes about 2.5 s, never 1 s without a step
    done = runs.get_run(db, run.id)
    assert (done.status, done.error, done.tool_count) == ("finished", None, 1)
    events = runs.events_after(db, run.id, 0)
    assert sum(e["data"].get("parent") == "a1" for e in events) == 8


async def test_heartbeats_are_no_sign_of_work(cfg, db, agents):
    beat = {"type": "tool_progress", "tool_use_id": "t1-heartbeat-0", "parent_tool_use_id": "t1", "heartbeat": True}
    agents.script("claude", {"lines": [claude_lines()[0], *[beat] * 40], "sleep": 0.1})
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    await run_one(cfg, db, timeout_s=0.8)
    assert runs.get_run(db, run.id).error == "Stopped after 1 s without any step."


async def test_a_run_that_never_stops_working_ends_at_the_longest_time(cfg, db, agents):
    agents.script("claude", {"lines": [claude_lines()[0], *subagent_steps(40)], "sleep": 0.1})
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    await run_one(cfg, db, timeout_s=0.8, max_s=1.2)
    done = runs.get_run(db, run.id)
    assert done.status == "error" and done.error.startswith("Stopped after 1 s, the longest a run may take")


async def test_a_command_left_in_the_background_does_not_fail_an_answered_run(cfg, db, agents):
    agents.script("claude", {"lines": claude_lines(), "hang": True})
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    await run_one(cfg, db, timeout_s=0.8)
    done = runs.get_run(db, run.id)
    assert (done.status, done.error, done.output, done.cost_usd) == ("finished", None, "All done.", 0.02)
    notes = [e["data"]["text"] for e in runs.events_after(db, run.id, 0) if e["kind"] == "note"]
    assert len(notes) == 1 and "still running in the background" in notes[0]


async def test_a_run_stopped_while_a_background_subagent_works_is_not_finished(cfg, db, agents):
    launched = {"type": "system", "subtype": "task_started", "task_id": "x", "tool_use_id": "a1",
                "task_type": "local_agent", "is_backgrounded": True}
    agents.script("claude", {"lines": [claude_lines()[0], launched, *claude_lines()[1:]], "hang": True})
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    await run_one(cfg, db, timeout_s=0.8)
    done = runs.get_run(db, run.id)
    assert (done.status, done.error) == ("error", "Stopped after 1 s without any step.")


async def test_cancel_running_run(cfg, db, agents):
    agents.script("claude", {"lines": [claude_lines()[0]], "hang": True})
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    runner = make_runner(cfg)
    task = asyncio.create_task(runner.run_forever())
    pid = await until(lambda: runs.get_run(db, run.id).agent_pid)
    await until(lambda: runs.get_run(db, run.id).session_id)
    runs.update_run(db, run.id, status="cancelling")
    await until(lambda: runs.get_run(db, run.id).status == "cancelled")
    assert not runs.pid_alive(pid)
    assert runs.get_run(db, run.id).error is None
    runner.request_stop()
    await asyncio.wait_for(task, 10)


async def test_max_parallel_two(cfg, db, agents):
    agents.script("claude", {"lines": [], "hang": True})
    ids = [runs.create_run(db, prompt=str(i), backend_choice="claude").id for i in range(3)]
    runner = make_runner(cfg)
    task = asyncio.create_task(runner.run_forever())
    await until(lambda: sum(runs.get_run(db, i).status == "running" for i in ids) == 2)
    await asyncio.sleep(0.4)
    assert [runs.get_run(db, i).status for i in ids].count("queued") == 1
    runner.request_stop()
    runner.request_stop()
    await asyncio.wait_for(task, 10)


async def test_sweep_orphans_marks_restart_error(cfg, db):
    dead = runs.create_run(db, prompt="a")
    runs.update_run(db, dead.id, status="running", agent_pid=999999)
    stopping = runs.create_run(db, prompt="b")
    runs.update_run(db, stopping.id, status="cancelling", agent_pid=999998)
    queued = runs.create_run(db, prompt="c")
    assert sweep_orphans(db) == 2
    assert (runs.get_run(db, dead.id).status, runs.get_run(db, dead.id).error) == ("error", RESTART_ERROR)
    assert runs.get_run(db, stopping.id).status == "cancelled"
    assert runs.get_run(db, queued.id).status == "queued"


async def test_drain_then_second_signal_kills(cfg, db, agents):
    agents.script("claude", {"lines": [claude_lines()[0]], "hang": True})
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    runner = make_runner(cfg)
    task = asyncio.create_task(runner.run_forever())
    await until(lambda: runs.get_run(db, run.id).session_id)
    later = runs.create_run(db, prompt="later", backend_choice="claude")
    runner.request_stop()
    await asyncio.sleep(0.5)
    assert runs.get_run(db, run.id).status == "running" and not task.done()
    assert runs.get_run(db, later.id).status == "queued"   # draining claims nothing new
    runner.request_stop()
    await asyncio.wait_for(task, 10)
    done = runs.get_run(db, run.id)
    assert (done.status, done.error) == ("error", RESTART_ERROR)


async def test_chat_run_adds_receipt_turn(cfg, db, agents):
    agents.script("claude", {"lines": claude_lines(text="First line.\n\nThe last paragraph.")})
    db.execute("INSERT INTO conversations(id, title, created_at, updated_at) VALUES ('c1', 't', '2026', '2026')")
    db.commit()
    run = runs.create_run(db, prompt="tidy up", backend_choice="claude", conversation_id="c1")
    await run_one(cfg, db)
    turn = db.execute("SELECT * FROM turns WHERE conversation_id = 'c1'").fetchone()
    assert turn["route"] == "run" and turn["status"] == "ok" and turn["question"] == "tidy up"
    assert turn["answer"].startswith(f"Run {run.id} finished in ") and turn["answer"].endswith("The last paragraph.")
    assert json.loads(turn["timings"]) == {"run_id": run.id}


async def test_failed_chat_run_says_so(cfg, db, agents):
    agents.script("claude", {"lines": [], "stderr": "Error: not logged in", "exit": 1})
    db.execute("INSERT INTO conversations(id, title, created_at, updated_at) VALUES ('c1', 't', '2026', '2026')")
    db.commit()
    run = runs.create_run(db, prompt="x", backend_choice="claude", conversation_id="c1")
    await run_one(cfg, db)
    turn = db.execute("SELECT * FROM turns").fetchone()
    assert turn["status"] == "error" and turn["answer"].startswith(f"Run {run.id} failed: ")


async def test_heartbeat_written(cfg, db, agents):
    runner = make_runner(cfg)
    task = asyncio.create_task(runner.run_forever())
    beat = await until(lambda: runs.read_heartbeat(db))
    assert beat["pid"] == os.getpid() and beat["slots_in_use"] == 0
    assert set(beat["info"]["backends"]) == {"claude", "opencode", "ollama", "cursor", "codex"}
    assert beat["info"]["max_parallel"] == 2
    assert beat["info"]["pin"] is None
    assert beat["info"]["models"] == {"claude": ["haiku", "sonnet", "opus", "fable"], "opencode": [],
                                      "cursor": ["auto"], "codex": []}
    runner.request_stop()
    await asyncio.wait_for(task, 10)


async def test_the_first_heartbeat_does_not_wait_for_the_model_listing(cfg, db):
    """opencode's first `models` starts its service and takes seconds: the page must not say "never started"."""
    runner = make_runner(cfg, list_models=True)
    seen = []
    runner._probe = lambda: {"opencode": True}

    def slow_listing():
        seen.append(runs.read_heartbeat(db) is not None)
        return ["opencode/free"]

    runner._opencode_models = slow_listing
    await runner._heartbeat()
    assert seen == [True]
    assert runs.read_heartbeat(db)["info"]["models"]["opencode"] == ["opencode/free"]


async def test_single_instance_lock(cfg, db):
    first = make_runner(cfg)
    task = asyncio.create_task(first.run_forever())
    await until(lambda: runs.read_heartbeat(db))
    with pytest.raises(RunnerBusy):
        await make_runner(cfg).run_forever()
    first.request_stop()
    await asyncio.wait_for(task, 10)


async def test_stall_watchdog_only_until_the_first_output(cfg, db, agents):
    # opencode reports a tool only when it ends, so a long command is silent: not a stall
    agents.script("opencode", {"lines": [{"type": "step_start", "sessionID": "ses_1", "part": {}}], "hang": True})
    run = runs.create_run(db, prompt="x", backend_choice="opencode")
    await run_one(cfg, db, timeout_s=2.0, stall_s={"opencode": 0.5, "ollama": 0.5})
    assert runs.get_run(db, run.id).error.startswith("Stopped after")


LIMIT_LOG = ('timestamp=2026-11-18T09:31:13.779Z level=ERROR run=4e5510f4 message="stream error" '
             'providerID=opencode error.error="AI_APICallError: Free usage limit reached. Free models work in OpenCode"')


async def test_opencode_usage_limit_mid_run_falls_back_to_claude(cfg, db, agents):
    # the real failure (2026-11-18): opencode logs the limit to stderr, then hangs with no more output
    agents.script("opencode", {"lines": [{"type": "step_start", "sessionID": "ses_1", "part": {}}],
                               "stderr": LIMIT_LOG, "hang": True})
    agents.script("claude", {"lines": claude_lines()})
    run = runs.create_run(db, prompt="x")
    started = time.monotonic()
    await run_one(cfg, db, timeout_s=5.0)
    assert time.monotonic() - started < 4
    done = runs.get_run(db, run.id)
    assert (done.status, done.backend, done.fallback_from) == ("finished", "claude", "opencode")
    note = [e for e in runs.events_after(db, run.id, 0) if e["kind"] == "note"][0]["data"]["text"]
    assert note == "opencode failed: opencode's free usage limit is reached. Trying again on claude."


async def test_opencode_usage_limit_on_an_explicit_backend_fails_fast(cfg, db, agents):
    agents.script("opencode", {"lines": [{"type": "step_start", "sessionID": "ses_1", "part": {}}],
                               "stderr": LIMIT_LOG, "hang": True})
    run = runs.create_run(db, prompt="x", backend_choice="opencode")
    await run_one(cfg, db, timeout_s=5.0)
    done = runs.get_run(db, run.id)
    assert (done.status, done.error) == ("error", "opencode's free usage limit is reached.")


async def test_fallback_note_reads_cleanly(cfg, db, agents):
    agents.script("opencode", {"lines": [], "hang": True})
    agents.script("claude", {"lines": claude_lines()})
    run = runs.create_run(db, prompt="x")
    await run_one(cfg, db)
    note = [e for e in runs.events_after(db, run.id, 0) if e["kind"] == "note"][0]["data"]["text"]
    assert note == ("opencode failed: opencode produced no output for 0.6 s (free model unavailable?). "
                    "Trying again on claude.")


async def test_stop_before_the_agent_starts_is_kept(cfg, db, agents):
    # Stop pressed between the claim and the start of the agent: no agent, run ends cancelled
    agents.script("claude", {"lines": claude_lines()})
    runs.create_run(db, prompt="x", backend_choice="claude")
    runner = make_runner(cfg)
    run = runs.claim_next(db, os.getpid())
    runs.update_run(db, run.id, status="cancelling")
    await runner.execute(run)
    assert runs.get_run(db, run.id).status == "cancelled"
    assert agents.calls() == []


async def test_stop_between_attempts_skips_the_fallback(cfg, db, agents):
    agents.script("opencode", {"lines": [], "stderr": "quota", "exit": 1})
    agents.script("claude", {"lines": claude_lines()})
    run = runs.create_run(db, prompt="x")
    runner = make_runner(cfg)
    original = runner._attempt

    async def attempt_then_stop(r, backend):
        result = await original(r, backend)
        runs.update_run(db, r.id, status="cancelling")   # the owner pressed Stop just now
        return result

    runner._attempt = attempt_then_stop
    await runner.execute(runs.claim_next(db, os.getpid()))
    assert runs.get_run(db, run.id).status == "cancelled"
    assert [c["argv"][0] for c in agents.calls()] == ["run"]


def test_request_stop_is_conditional(db):
    queued = runs.create_run(db, prompt="a")
    assert runs.request_stop(db, queued.id).status == "cancelled"
    claimed = runs.create_run(db, prompt="b")
    runs.claim_next(db, 1)
    assert runs.request_stop(db, claimed.id).status == "cancelling"
    assert runs.request_stop(db, claimed.id).status == "cancelling"
    runs.update_run(db, claimed.id, status="finished")
    assert runs.request_stop(db, claimed.id).status == "finished"


async def test_a_run_that_finished_stays_finished_when_stop_comes_late(cfg, db, agents):
    agents.script("claude", {"lines": claude_lines()})
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    runner = make_runner(cfg)
    original = runner._attempt

    async def attempt_then_stop(r, backend):
        result = await original(r, backend)
        runs.update_run(db, r.id, status="cancelling")
        return result

    runner._attempt = attempt_then_stop
    await runner.execute(runs.claim_next(db, os.getpid()))
    assert runs.get_run(db, run.id).status == "finished"


# -- the scheduler and the review queue live in the runner (Phase 4a) ----------

def test_runner_seeds_chores_and_fires_due_schedules(cfg, db, tmp_path):
    from datetime import datetime, timedelta
    from nova import schedules
    cfg = replace(cfg, runs_max_parallel=0, claude_home=tmp_path / "claude", runs_local_agent="agent.py")  # queue only
    for name in ("memory-observe", "health-check", "skill-lifecycle", "dream"):
        (cfg.claude_home / "skills" / name).mkdir(parents=True)
        (cfg.claude_home / "skills" / name / "SKILL.md").write_text("x")
    runner = make_runner(cfg, chores_every_s=0)
    past = datetime.now().astimezone() - timedelta(minutes=5)
    sched = schedules.add_schedule(db, label="once", prompt="say hi", run_at=past, now=past)
    cfg.review_queue_dir.mkdir()
    (cfg.review_queue_dir / "s.json").write_text('{"session_id": "s", "tool_count": 9}')
    asyncio.run(runner.tick())
    labels = {s.label for s in schedules.list_schedules(db)}
    assert {"memory-observe", "health-check", "skill-lifecycle", "dream"} <= labels
    prompts = {r.prompt.splitlines()[0] for r in runs.list_runs(db)}
    assert "say hi" in prompts and "Review session s." in prompts
    assert schedules.get_schedule(db, sched.id).last_run_id is not None


async def test_the_agents_text_is_saved_while_it_still_works(cfg, db, agents):
    delta = {"type": "stream_event", "event": {"type": "content_block_delta",
                                                "delta": {"type": "text_delta", "text": "Looking at the files"}}}
    agents.script("claude", {"lines": [claude_lines()[0], delta], "hang": True})
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    runner = make_runner(cfg)
    task = asyncio.create_task(runner.run_forever())
    texts = await until(lambda: [e for e in runs.events_after(db, run.id, 0) if e["kind"] == "text"], timeout=5)
    assert texts[0]["data"]["text"] == "Looking at the files"
    assert runs.get_run(db, run.id).status == "running"  # seen live, before the agent is done
    runs.update_run(db, run.id, status="cancelling")
    await until(lambda: runs.get_run(db, run.id).status == "cancelled")
    runner.request_stop()
    await asyncio.wait_for(task, 10)


def test_runner_sweeps_old_uploads(cfg, db):
    import os, time
    from nova import uploads
    old = uploads.save(cfg.uploads_dir, "left.txt", b"x")
    t = time.time() - 2 * 24 * 3600
    for p in [cfg.uploads_dir / old["id"], *(cfg.uploads_dir / old["id"]).iterdir()]:
        os.utime(p, (t, t))
    runner = make_runner(replace(cfg, runs_max_parallel=0), chores_every_s=0)
    asyncio.run(runner.tick())
    assert not (cfg.uploads_dir / old["id"]).exists()


# -- projects --------------------------------------------------------------------

def project_run(cfg, db, tmp_path, *, break_base=False, prompt="Rename the field", **more):
    from nova import projects
    from test_projects import repo
    cli, api = repo(tmp_path, "cli"), repo(tmp_path, "api")
    project = projects.save_project(db, {"name": "Telemetry", "repos": [
        {"path": cli, "role": "CLI"}, {"path": api, "role": "API", "test": "true"}]})
    if break_base:
        subprocess.run(["git", "-C", api, "branch", "-m", "main", "trunk"], check=True)
    run_id = runs.new_run_id()
    change = projects.open_change(db, cfg, project, run_id, in_place=False)
    run = runs.create_run(db, prompt=prompt, backend_choice="claude", workspace=str(change.folder),
                          change_id=change.id, run_id=run_id, **more)
    return run, change, cli


async def test_project_run_works_in_its_worktrees(cfg, db, agents, tmp_path):
    from nova import projects
    agents.script("claude", {"lines": claude_lines(), "write": {"cli/feature.txt": "new\n"}})
    run, change, cli = project_run(cfg, db, tmp_path)
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert done.status == "finished"
    assert agents.calls()[0]["cwd"] == str(change.folder)
    files = subprocess.run(["git", "-C", cli, "show", "--name-only", "--format=", f"nova/{run.id}"],
                           capture_output=True, text=True, check=True).stdout.split()
    assert files == ["feature.txt"]
    notes = [e["data"]["text"] for e in runs.events_after(db, run.id, 0) if e["kind"] == "note"]
    assert any(n.startswith("Working in 2 repos") for n in notes)
    assert "api: tests passed" in notes
    assert projects.get_change(db, run.id).tests["api"]["code"] == 0
    turns = {r["name"]: r["turns"] for r in projects.status(
        projects.get_change(db, run.id), projects.get_project(db, change.project_id))["repos"]}
    assert turns == {"cli": {run.id: [{"path": "feature.txt", "added": 1, "removed": 0}]}, "api": {}}


async def test_prepare_failure_fails_the_run(cfg, db, agents, tmp_path):
    agents.script("claude", {"lines": claude_lines()})
    run, change, cli = project_run(cfg, db, tmp_path, break_base=True)
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert done.status == "error" and "api" in done.error and "main" in done.error
    assert agents.calls() == []


async def test_closed_change_is_not_prepared_again(cfg, db, agents, tmp_path):
    from nova import projects
    agents.script("claude", {"lines": claude_lines()})
    run, change, cli = project_run(cfg, db, tmp_path)
    projects.discard(db, change, projects.get_project(db, change.project_id))
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert done.status == "error" and "already discarded" in done.error
    assert agents.calls() == []
    assert not change.folder.exists()
    branches = subprocess.run(["git", "-C", cli, "branch", "--list", f"nova/{run.id}"],
                              capture_output=True, text=True, check=True).stdout
    assert branches.strip() == ""


async def test_cancelled_run_commits_but_does_not_test(cfg, db, agents, tmp_path):
    from nova import projects
    agents.script("claude", {"lines": [claude_lines()[0]], "write": {"cli/half.txt": "half\n"}, "hang": True})
    run, change, cli = project_run(cfg, db, tmp_path)
    runner = make_runner(cfg)
    task = asyncio.create_task(runner.run_forever())
    try:
        await until(lambda: runs.get_run(db, run.id).status == "running" and agents.calls())
        await asyncio.sleep(0.3)
        runs.request_stop(db, run.id)
        await until(lambda: runs.get_run(db, run.id).status in runs.FINAL)
    finally:
        runner.request_stop()
        runner.request_stop()
        await task
    assert runs.get_run(db, run.id).status == "cancelled"
    log = subprocess.run(["git", "-C", cli, "log", "-1", "--format=%s", f"nova/{run.id}"],
                         capture_output=True, text=True, check=True).stdout.strip()
    assert log == f"NOVA {run.id}: Rename the field"
    assert projects.get_change(db, run.id).tests == {}


async def test_a_compact_run_in_a_project_does_not_run_the_tests(cfg, db, agents, tmp_path):
    from nova import projects
    agents.script("claude", {"lines": compact_lines()})
    run, _, _ = project_run(cfg, db, tmp_path, prompt="/compact", session_id="abc-1")
    await run_one(cfg, db)
    assert runs.get_run(db, run.id).status == "finished"
    assert projects.get_change(db, run.id).tests == {}
    notes = [e["data"]["text"] for e in runs.events_after(db, run.id, 0) if e["kind"] == "note"]
    assert "api: tests passed" not in notes


FIXTURES = Path(__file__).parent / "fixtures"


def fixture_lines(name):
    return (FIXTURES / name).read_text().splitlines()


async def test_cursor_run_from_the_recorded_stream(cfg, db, agents):
    agents.script("cursor", {"lines": fixture_lines("cursor_stream.jsonl")})
    run = runs.create_run(db, prompt="do it", backend_choice="cursor")
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert (done.status, done.backend, done.model) == ("finished", "cursor", "auto")
    assert done.output == "Let me look.All done." and done.tool_count == 3
    assert done.session_id == "c1b2f3a4-0000-4000-8000-00000000cafe"
    call = agents.calls()[0]
    assert call["stdin"] == f"do it\n\n{ASK_RULE}" and "--force" in call["argv"]


async def test_codex_run_from_the_recorded_stream(cfg, db, agents):
    agents.script("codex", {"lines": fixture_lines("codex_stream.jsonl")})
    run = runs.create_run(db, prompt="do it", backend_choice="codex", mode="ask")
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert (done.status, done.backend, done.output) == ("finished", "codex", "All done.")
    assert done.session_id == "019a0000-aaaa-7000-8000-000000000001" and done.input_tokens == 120
    argv = agents.calls()[0]["argv"]
    assert argv[0] == "exec" and argv[argv.index("--sandbox") + 1] == "read-only" and argv[-1] == "-"


async def test_cursor_not_logged_in_ends_with_the_way_to_log_in(cfg, db, agents):
    agents.script("cursor", {"stderr": "Error: Authentication required. Please run 'agent login' first.", "exit": 1})
    run = runs.create_run(db, prompt="x", backend_choice="cursor")
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert done.status == "error" and "cursor-agent login" in done.error


async def test_codex_not_logged_in_ends_with_the_way_to_log_in(cfg, db, agents):
    agents.script("codex", {"lines": [{"type": "error", "message": "Not logged in. Run `codex login` or set OPENAI_API_KEY"},
                                      {"type": "turn.failed", "error": {"message": "Not logged in"}}], "exit": 1})
    run = runs.create_run(db, prompt="x", backend_choice="codex")
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert done.status == "error" and "codex login" in done.error and "OPENAI_API_KEY" in done.error


async def test_a_pinned_machine_runs_everything_there_and_never_falls_back(cfg, db, agents):
    from dataclasses import replace
    agents.script("opencode", {"lines": [{"type": "error", "sessionID": "ses_1",
                                          "error": {"data": {"message": "Free usage limit reached"}}}], "exit": 1})
    agents.script("claude", {"lines": claude_lines()})
    run = runs.create_run(db, prompt="x", model_choice="haiku")
    await run_one(replace(cfg, runs_pin="opencode"), db)
    done = runs.get_run(db, run.id)
    assert (done.status, done.backend, done.fallback_from) == ("error", "opencode", None)
    assert [c["argv"][0] for c in agents.calls()] == ["run"]


async def test_a_session_that_cannot_be_resumed_starts_fresh_with_a_note(cfg, db, agents):
    agents.script("cursor", {"lines": fixture_lines("cursor_stream.jsonl")})
    run = runs.create_run(db, prompt="x", backend_choice="cursor", session_id="--flag")
    await run_one(cfg, db)
    assert runs.get_run(db, run.id).status == "finished"
    assert "--flag" not in agents.calls()[0]["argv"] and "--resume" not in agents.calls()[0]["argv"]
    notes = [e["data"]["text"] for e in runs.events_after(db, run.id, 0) if e["kind"] == "note"]
    assert any(t.startswith("Starting fresh:") for t in notes)


async def test_claude_not_logged_in_gets_novas_wording(cfg, db, agents):
    agents.script("claude", {"lines": [{"type": "result", "subtype": "success", "is_error": True,
                                        "result": "Not logged in · Please run /login", "session_id": "s"}], "exit": 1})
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    await run_one(cfg, db)
    assert "run `claude` once to log in" in runs.get_run(db, run.id).error


async def test_a_claude_answer_that_mentions_login_is_not_rewritten(cfg, db, agents):
    agents.script("claude", {"lines": claude_lines(text="Please run /login if you see not logged in errors.")})
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert done.status == "finished" and "/login" in done.output


def test_only_the_agents_a_machine_has_are_reported(cfg, tmp_path):
    from dataclasses import replace
    gone = str(tmp_path / "nowhere" / "agent")
    # Cursor and Codex not installed and not named: left out, so the Overview never calls them "not available"
    bare = replace(cfg, ollama_url="http://127.0.0.1:9", cursor_bin="no-such-cursor-agent",
                   codex_bin="no-such-codex")
    found = make_runner(bare)._probe()
    assert found["claude"] and found["opencode"] and "ollama" in found
    assert "cursor" not in found and "codex" not in found
    # named in nova.toml but missing: reported as down
    named = replace(bare, codex_bin=gone, codex_explicit=True)
    assert make_runner(named)._probe()["codex"] is False


def test_a_service_started_at_boot_still_finds_the_agents_in_the_users_bin_folder(cfg, tmp_path, monkeypatch):
    from dataclasses import replace

    from nova.cli import add_user_bin
    # a user service started at boot, before any login, gets this PATH: Claude Code in ~/.local/bin is not on it
    home = tmp_path / "home"
    agent = home / ".local" / "bin" / "boot-agent"
    agent.parent.mkdir(parents=True)
    agent.write_text("#!/bin/sh\n")
    agent.chmod(0o755)
    monkeypatch.setenv("PATH", "/usr/local/bin:/usr/bin")
    boot = replace(cfg, ollama_url="http://127.0.0.1:9", claude_bin="boot-agent")
    assert make_runner(boot)._probe()["claude"] is False
    add_user_bin(home=home)
    assert make_runner(boot)._probe()["claude"] is True
    assert os.environ["PATH"] == f"/usr/local/bin:/usr/bin:{home / '.local' / 'bin'}"  # what is already there wins
    add_user_bin(home=home)
    assert os.environ["PATH"].count(str(home / ".local" / "bin")) == 1


def test_the_ollama_backend_is_up_when_only_the_llamacpp_server_answers(cfg, monkeypatch):
    from dataclasses import replace
    import httpx
    seen = []

    def get(url, **kw):
        seen.append(url)
        if url.startswith("http://127.0.0.1:8092"):
            return httpx.Response(200, request=httpx.Request("GET", url))
        raise httpx.ConnectError("refused")

    monkeypatch.setattr("nova.runner.httpx.get", get)
    down = replace(cfg, ollama_url="http://127.0.0.1:9")
    assert make_runner(down)._probe()["ollama"] is False
    assert make_runner(replace(down, llamacpp_url="http://127.0.0.1:8092"))._probe()["ollama"] is True
    assert "http://127.0.0.1:8092/health" in seen


async def test_an_ollama_model_is_refused_with_a_plain_sentence_while_only_the_llamacpp_server_answers(cfg, db, agents, monkeypatch):
    from dataclasses import replace
    import httpx

    def get(url, **kw):
        if url.startswith("http://127.0.0.1:8092"):
            return httpx.Response(200, request=httpx.Request("GET", url))
        raise httpx.ConnectError("refused")

    monkeypatch.setattr("nova.runner.httpx.get", get)
    agents.script("claude", {"lines": claude_lines()})
    both = replace(cfg, ollama_url="http://127.0.0.1:9", llamacpp_url="http://127.0.0.1:8092")
    refused = runs.create_run(db, prompt="x", backend_choice="ollama", model_choice="qwen3.5:9b")
    served = runs.create_run(db, prompt="x", backend_choice="ollama", model_choice="llamacpp/qwen4")
    await run_one(both, db)
    done = runs.get_run(db, refused.id)
    assert done.status == "error"
    assert done.error == ("Ollama is not answering at http://127.0.0.1:9, so qwen3.5:9b cannot run: "
                          "start Ollama or pick a llamacpp/ model.")
    assert runs.get_run(db, served.id).status == "finished"


async def test_an_ollama_model_runs_when_ollama_came_back_since_the_last_probe(cfg, db, agents, monkeypatch):
    from dataclasses import replace
    import httpx
    asked = []

    def get(url, **kw):
        asked.append(url)
        if url.startswith("http://127.0.0.1:8092") or asked.count(url) > 1:  # Ollama is down for the first probe only
            return httpx.Response(200, request=httpx.Request("GET", url))
        raise httpx.ConnectError("refused")

    monkeypatch.setattr("nova.runner.httpx.get", get)
    agents.script("claude", {"lines": claude_lines()})
    both = replace(cfg, ollama_url="http://127.0.0.1:9", llamacpp_url="http://127.0.0.1:8092")
    run = runs.create_run(db, prompt="x", backend_choice="ollama", model_choice="qwen3.5:9b")
    await run_one(both, db)
    assert runs.get_run(db, run.id).status == "finished"


async def test_a_reply_on_another_agent_gets_the_conversation(cfg, db, agents):
    agents.script("claude", {"lines": claude_lines("Second answer.")})
    first = runs.create_run(db, prompt="first question", backend_choice="opencode")
    runs.update_run(db, first.id, status="finished", backend="opencode", model="opencode/m",
                    session_id="ses_1", output="first answer")
    reply = runs.create_run(db, prompt="next question", backend_choice="claude", model_choice="sonnet",
                            session_id="ses_1", parent_run_id=first.id, follow_up=True)
    await run_one(cfg, db)
    call = agents.calls()[0]
    assert "--resume" not in call["argv"]
    assert call["stdin"].startswith("This continues an earlier conversation")
    assert "--- message 1 of 1: you ---\nfirst question" in call["stdin"] and "first answer" in call["stdin"]
    assert call["stdin"].endswith(f"next question\n\n{ASK_RULE}")
    notes = [e["data"]["text"] for e in runs.events_after(db, reply.id, 0) if e["kind"] == "note"]
    assert notes and notes[0].startswith("Continuing on claude: ") and "1 earlier message)" in notes[0]


async def test_a_first_run_on_a_foreign_session_starts_fresh_as_before(cfg, db, agents):
    agents.script("claude", {"lines": claude_lines()})
    run = runs.create_run(db, prompt="x", backend_choice="claude", session_id="ses_1")
    await run_one(cfg, db)
    assert agents.calls()[0]["stdin"] == f"x\n\n{ASK_RULE}"
    notes = [e["data"]["text"] for e in runs.events_after(db, run.id, 0) if e["kind"] == "note"]
    assert notes and notes[0].startswith("Starting fresh: ")


async def test_a_reply_that_falls_back_gets_the_conversation(cfg, db, agents):
    agents.script("opencode", {"lines": [], "hang": True})
    agents.script("claude", {"lines": claude_lines()})
    first = runs.create_run(db, prompt="first question", backend_choice="opencode")
    runs.update_run(db, first.id, status="finished", backend="opencode", output="first answer", session_id="ses_1")
    runs.create_run(db, prompt="next question", session_id="ses_1", parent_run_id=first.id, follow_up=True)  # auto
    await run_one(cfg, db)
    claude_call = agents.calls()[-1]
    assert "--resume" not in claude_call["argv"]
    assert "first answer" in claude_call["stdin"] and claude_call["stdin"].endswith(f"next question\n\n{ASK_RULE}")


async def test_a_reply_without_a_session_still_passes_the_conversation(cfg, db, agents):
    agents.script("codex", {"lines": []})
    first = runs.create_run(db, prompt="first question", backend_choice="claude")
    runs.update_run(db, first.id, status="finished", backend="claude", output="first answer", session_id="abc-1")
    reply = runs.create_run(db, prompt="next question", backend_choice="codex", parent_run_id=first.id, follow_up=True)
    await run_one(cfg, db)
    assert "first answer" in agents.calls()[0]["stdin"]
    notes = [e["data"]["text"] for e in runs.events_after(db, reply.id, 0) if e["kind"] == "note"]
    assert notes[0] == ("Continuing on codex: the earlier session cannot be used; "
                        "the conversation so far is passed along (1 earlier message).")


async def test_a_handover_names_the_files_of_earlier_messages(cfg, db, agents, tmp_path):
    agents.script("claude", {"lines": claude_lines()})
    old, new = ({"id": c * 16, "name": f"{c}.png", "kind": "image", "size": 9, "path": str(tmp_path / f"{c}.png")}
                for c in "ab")
    Path(old["path"]).write_bytes(b"x")
    first = runs.create_run(db, prompt="first question", backend_choice="opencode", attachments=[old])
    runs.update_run(db, first.id, status="finished", backend="opencode", output="first answer", session_id="ses_1")
    runs.create_run(db, prompt="next question", backend_choice="claude", session_id="ses_1",
                    parent_run_id=first.id, follow_up=True, attachments=[new])
    await run_one(cfg, db)
    before, after = agents.calls()[0]["stdin"].split("--- the new message ---")
    assert old["path"] in before and new["path"] not in before
    assert new["path"] in after and old["path"] not in after


async def test_a_restart_gets_no_handover(cfg, db, agents):
    agents.script("claude", {"lines": claude_lines()})
    first = runs.create_run(db, prompt="first question", backend_choice="claude")
    runs.update_run(db, first.id, status="finished", backend="claude", output="first answer")
    again = runs.create_run(db, prompt="first question", backend_choice="claude", session_id="ses_1", parent_run_id=first.id)
    await run_one(cfg, db)
    assert agents.calls()[0]["stdin"] == f"first question\n\n{ASK_RULE}"
    notes = [e["data"]["text"] for e in runs.events_after(db, again.id, 0) if e["kind"] == "note"]
    assert notes and notes[0].startswith("Starting fresh: ")


async def test_a_fallback_on_a_restart_gets_no_handover(cfg, db, agents):
    agents.script("opencode", {"lines": [], "hang": True})
    agents.script("claude", {"lines": claude_lines()})
    first = runs.create_run(db, prompt="first question", backend_choice="opencode")
    runs.update_run(db, first.id, status="finished", backend="opencode", output="first answer")
    runs.create_run(db, prompt="first question", parent_run_id=first.id)  # auto, as a restart makes it
    await run_one(cfg, db)
    assert agents.calls()[-1]["stdin"] == f"first question\n\n{ASK_RULE}"


async def test_a_new_session_gets_the_ask_rule_but_the_stored_prompt_does_not(cfg, db, agents):
    agents.script("claude", {"lines": claude_lines()})
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    await run_one(cfg, db)
    call = agents.calls()[0]
    assert call["stdin"] == f"x\n\n{ASK_RULE}"
    assert Path(call["env"]["PROMPT_FILE"]).read_text() == call["stdin"]
    assert runs.get_run(db, run.id).prompt == "x"


async def test_a_reply_that_resumes_its_session_gets_no_ask_rule(cfg, db, agents):
    agents.script("claude", {"lines": claude_lines()})
    first = runs.create_run(db, prompt="first question", backend_choice="claude")
    runs.update_run(db, first.id, status="finished", backend="claude", output="first answer", session_id="abc-1")
    runs.create_run(db, prompt="next question", backend_choice="claude", session_id="abc-1",
                    parent_run_id=first.id, follow_up=True)
    await run_one(cfg, db)
    call = agents.calls()[0]
    assert "--resume" in call["argv"] and call["stdin"] == "next question"


async def test_the_local_backend_gets_no_ask_rule(cfg, db, agents):
    agents.script("claude", {"lines": []})
    cfg = replace(cfg, runs_local_agent=agents.bins["claude"])
    run = runs.create_run(db, prompt="x", model_choice="local/ollama")
    await run_one(cfg, db)
    assert (cfg.runs_dir / run.id / "prompt").read_text() == "x"


def add_call(db, run_id, n, tool, arg, ok=True, result=""):
    runs.append_event(db, run_id, "tool_start", {"id": f"c{n}", "tool": tool, "arg": arg, "input": ""})
    runs.append_event(db, run_id, "tool_end", {"id": f"c{n}", "tool": tool, "ok": ok, "result": result})


def loop_alerts(db, run_id):
    return [a["kind"] for a in runs.alerts(db, [run_id]).get(run_id, [])]


def test_loop_guard_alerts_once_per_kind_without_jev(cfg, db):
    told = []
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    runner = make_runner(cfg, notify=lambda title, body: told.append(body))  # jev=None
    runner.active[run.id] = None
    for n in range(3):
        add_call(db, run.id, n, "Bash", "make", False, "boom")
    runner._loop_guard()
    runner._loop_guard()
    for n in range(3, 8):
        add_call(db, run.id, n, "Bash", "gh run view 1" if n % 2 else "sleep 30")
    runner._loop_guard()
    for n in range(8, 12):
        add_call(db, run.id, n, "Bash", "gh run view 1" if n % 2 else "sleep 30")
    runner._loop_guard()
    runner._loop_guard()
    assert loop_alerts(db, run.id) == ["loop_fail", "loop_poll"]
    assert len(told) == 2 and "same failing call 3 times" in runs.alerts(db, [run.id])[run.id][0]["text"]
    assert runs.get_run(db, run.id).status == "queued"  # alert only


def test_a_gate_block_alerts_once_per_reason_even_with_the_loop_guard_off(cfg, db):
    told = []
    cfg = replace(cfg, runs_loop_repeat=0)
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    restart = "Blocked: this is a NOVA run, and its agent is a child of nova-runner."
    add_call(db, run.id, 0, "Bash", "gh release create v1", False, f"PreToolUse:Bash hook error: {restart}")
    add_call(db, run.id, 1, "Bash", "make", False, "Blocked by the firewall")  # an ordinary failure
    add_call(db, run.id, 2, "bash", "cp a b", False, "Blocked: writes to the Claude skills folders `right` <b>now</b>")  # opencode
    add_call(db, run.id, 3, "Bash", "gh release create v1", False, f"PreToolUse:Bash hook error: {restart}")
    add_call(db, run.id, 4, "Bash", "cat notes", True, restart)  # a call that worked and only shows the text
    for _ in range(2):  # a second runner starts from the events already there
        runner = make_runner(cfg, notify=lambda title, body: told.append(body))
        runner.active[run.id] = None
        runner._loop_guard()
        runner._loop_guard()
    alerts = runs.alerts(db, [run.id])[run.id]
    assert [a["kind"] for a in alerts] == ["gate_block", "gate_block"] and len(told) == 2
    assert alerts[0]["text"].endswith(f"that step was not done: {restart}")
    assert alerts[1]["text"].endswith("Blocked: writes to the Claude skills folders right bnow/b")
    assert runs.get_run(db, run.id).status == "queued"  # alert only
    add_call(db, run.id, 5, "Bash", "rm -rf /x", False, "Jev command check: destructive. Blocked as clearly harmful.")
    runner._done(run.id)  # the run ended before the next look
    assert len(runs.alerts(db, [run.id])[run.id]) == 3 and "Jev command check: destructive" in told[-1]


def test_loop_guard_does_not_repeat_after_a_restart(cfg, db):
    told = []
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    for n in range(3):
        add_call(db, run.id, n, "Bash", "make", False, "boom")
    for _ in range(2):  # a second runner starts from the events already there
        runner = make_runner(cfg, notify=lambda title, body: told.append(body))
        runner.active[run.id] = None
        runner._loop_guard()
    assert loop_alerts(db, run.id) == ["loop_fail"] and len(told) == 1


def test_loop_guard_off_and_forgets_finished_runs(cfg, db):
    run = runs.create_run(db, prompt="x", backend_choice="claude")
    for n in range(5):
        add_call(db, run.id, n, "Bash", "make", False, "boom")
    runner = make_runner(replace(cfg, runs_loop_repeat=0))
    runner.active[run.id] = None
    runner._loop_guard()
    assert loop_alerts(db, run.id) == []
    runner = make_runner(cfg)
    runner.active[run.id] = None
    runner._loop_guard()
    del runner.active[run.id]
    runner._loop_guard()
    assert runner._guards == {}


def compact_lines(session="abc-1"):
    return [
        {"type": "system", "subtype": "init", "session_id": session, "model": "claude-haiku-5-5"},
        {"type": "system", "subtype": "compact_boundary", "session_id": session,
         "compact_metadata": {"trigger": "manual", "pre_tokens": 50050, "post_tokens": 14509}},
        {"type": "user", "session_id": session, "message": {"content": "<local-command-stdout>Compacted </local-command-stdout>"}},
        {"type": "result", "subtype": "success", "is_error": False, "num_turns": 0, "total_cost_usd": 0.01,
         "session_id": session, "usage": {"input_tokens": 0, "output_tokens": 0}},
    ]


def compact_after(db, **kw):
    first = runs.create_run(db, prompt="first question", backend_choice=kw.get("backend_choice", "claude"))
    runs.update_run(db, first.id, status="finished", backend="claude", output="first answer", session_id=kw.get("first_session", "abc-1"))
    return runs.create_run(db, prompt="/compact", parent_run_id=first.id, follow_up=True,
                           **{k: v for k, v in kw.items() if k != "first_session"})


async def test_a_compact_run_resumes_the_session_and_finishes_without_an_answer(cfg, db, agents):
    agents.script("claude", {"lines": compact_lines()})
    run = compact_after(db, backend_choice="claude", session_id="abc-1")
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert (done.status, done.error, done.output, done.session_id) == ("finished", None, "", "abc-1")
    call = agents.calls()[0]
    assert "--resume" in call["argv"] and call["stdin"] == "/compact"
    kinds = [(e["kind"], e["data"]) for e in runs.events_after(db, run.id, 0) if e["kind"] in ("note", "usage")]
    assert not [k for k, _ in kinds if k == "usage"]
    assert any(k == "note" and d.get("compact") for k, d in kinds)


async def test_a_compact_run_without_a_session_never_reaches_an_agent(cfg, db, agents):
    run = compact_after(db, backend_choice="claude", first_session=None)
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert (done.status, done.error) == ("error", "There is no Claude session to compact.")
    assert agents.calls() == []
    assert not [e for e in runs.events_after(db, run.id, 0) if e["kind"] == "note"]  # no handover, no "starting fresh"


async def test_a_compact_run_on_another_backend_never_reaches_an_agent_and_does_not_fail_over(cfg, db, agents):
    agents.script("claude", {"lines": claude_lines()})
    run = compact_after(db, backend_choice="auto", session_id="ses_1", first_session="ses_1")
    await run_one(cfg, db)
    done = runs.get_run(db, run.id)
    assert (done.status, done.error, done.session_id) == ("error", "There is no Claude session to compact.", "ses_1")
    assert done.fallback_from is None
    assert agents.calls() == []


ANSWER = "11111111-2222-4333-8444-555555555555"


def branched(db, backend="claude", session="abc-1"):
    """first and second answered; the third replies to the first (the second was left behind)."""
    first = runs.create_run(db, prompt="first question", backend_choice=backend)
    runs.update_run(db, first.id, status="finished", backend=backend, output="first answer", session_id=session)
    second = runs.create_run(db, prompt="second question", backend_choice=backend, session_id=session,
                             parent_run_id=first.id, follow_up=True)
    runs.update_run(db, second.id, status="finished", backend=backend, output="second answer", session_id=session)
    return runs.create_run(db, prompt="third question", backend_choice=backend, session_id=session,
                           parent_run_id=first.id, follow_up=True, resume_at=ANSWER)


async def test_going_back_resumes_a_copy_of_the_session_and_keeps_the_new_session_id(cfg, db, agents):
    agents.script("claude", {"lines": claude_lines(session="sess-new")})
    third = branched(db)
    await run_one(cfg, db)
    argv = agents.calls()[0]["argv"]
    i = argv.index("--resume")
    assert argv[i:i + 4] == ["--resume", "abc-1", "--resume-session-at", ANSWER] and "--fork-session" in argv
    assert runs.get_run(db, third.id).session_id == "sess-new"


async def test_going_back_on_another_agent_passes_only_the_kept_messages(cfg, db, agents):
    agents.script("claude", {"lines": claude_lines()})
    third = branched(db, session="ses_1")  # an opencode session: Claude cannot resume it
    await run_one(cfg, db)
    stdin = agents.calls()[0]["stdin"]
    assert "first answer" in stdin and "second" not in stdin
    assert "--resume-session-at" not in agents.calls()[0]["argv"]
    assert runs.get_run(db, third.id).status in runs.FINAL


async def test_a_going_back_run_that_falls_back_gets_only_the_kept_messages(cfg, db, agents):
    agents.script("claude", {"lines": [], "exit": 1, "stderr": "Claude AI usage limit reached|1999999999"})
    agents.script("opencode", {"lines": opencode_lines()})
    branched(db, backend="auto")
    await run_one(cfg, db)
    last = agents.calls()[-1]
    assert "--resume-session-at" not in last["argv"]
    assert "first answer" in last["stdin"] and "second" not in last["stdin"]
