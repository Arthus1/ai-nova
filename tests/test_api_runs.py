import json

import pytest
from fastapi.testclient import TestClient

from nova import runs
from nova.backends import agent_command
from nova.api import create_app
from nova.chat import run_request
from nova.net import Outbound
from nova.store import open_db

from test_api import ApiShelf, parse_sse
from test_chat import FakeBrain

BASE = "http://127.0.0.1:4700"


@pytest.fixture
def env(cfg):
    (cfg.ui_dist).mkdir(parents=True)
    (cfg.ui_dist / "index.html").write_text("<!doctype html><div id=\"root\"></div>")
    app = create_app(cfg, shelf=ApiShelf(FakeBrain()), outbound=Outbound())
    db = open_db(cfg.db_path)
    with TestClient(app, base_url=BASE) as client:
        yield client, db, cfg


def alive(db):
    runs.write_heartbeat(db, 1234, 0, {"backends": {"claude": True, "opencode": True, "ollama": False},
                                       "models": {"opencode": ["opencode/a"]}, "pin": None, "max_parallel": 2})


def post(client, path, body=None):
    return client.post(path, json=body if body is not None else {})


# -- queueing -----------------------------------------------------------------

def test_queue_a_run(env):
    client, db, _ = env
    alive(db)
    r = post(client, "/api/runs", {"prompt": "check health", "skill": "graft", "mode": "ask",
                                   "backend": "claude", "model": "sonnet"})
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "queued" and body["skill"] == "graft" and body["backend_choice"] == "claude"
    assert runs.get_run(db, body["id"]).model_choice == "sonnet"


def test_runner_down_refuses(env):
    client, db, _ = env
    r = post(client, "/api/runs", {"prompt": "x"})
    assert r.status_code == 409
    assert r.json()["error"] == "NOVA's runner is not running. Start it with: uv run nova runner"
    db.execute("UPDATE runner_heartbeat SET at = at")  # no row: still nothing queued
    assert runs.list_runs(db) == []


def test_stale_heartbeat_is_down(env):
    client, db, _ = env
    alive(db)
    db.execute("UPDATE runner_heartbeat SET at = at - 30")
    db.commit()
    assert post(client, "/api/runs", {"prompt": "x"}).status_code == 409
    assert client.get("/api/runner").json()["alive"] is False


@pytest.mark.parametrize("body", [
    {"prompt": "   "}, {}, {"prompt": 3}, {"prompt": "x" * 20001},
    {"prompt": "x", "mode": "yolo"}, {"prompt": "x", "backend": "gpt"},
    {"prompt": "x", "model": "--help"}, {"prompt": "x", "skill": "no-such-skill"},
    {"prompt": "x", "workspace": "/no/such/dir"},
])
def test_bad_run_requests(env, body):
    client, db, _ = env
    alive(db)
    r = post(client, "/api/runs", body)
    assert r.status_code == 400 and r.json()["error"]


def test_twenty_thousand_characters_is_fine(env):
    client, db, _ = env
    alive(db)
    assert post(client, "/api/runs", {"prompt": "x" * 20000}).status_code == 201


def test_list_get_and_404(env):
    client, db, _ = env
    alive(db)
    run_id = post(client, "/api/runs", {"prompt": "a"}).json()["id"]
    runs.append_event(db, run_id, "tool_start", {"id": "t1", "tool": "Bash", "arg": "ls"})
    assert [r["id"] for r in client.get("/api/runs").json()] == [run_id]
    detail = client.get(f"/api/runs/{run_id}").json()
    assert detail["run"]["id"] == run_id and detail["events"][0]["data"]["tool"] == "Bash"
    assert client.get("/api/runs/r-000000").status_code == 404


def test_runner_info(env):
    client, db, _ = env
    assert client.get("/api/runner").json()["alive"] is False
    alive(db)
    info = client.get("/api/runner").json()
    assert info["alive"] is True and info["max_parallel"] == 2
    assert info["backends"]["claude"] is True and info["models"]["opencode"] == ["opencode/a"]
    assert info["pin"] is None and info["default_backend"] == "auto"


def test_skills_list(env):
    client, _, _ = env
    skills = client.get("/api/skills").json()
    graft = next(s for s in skills if s["name"] == "graft")  # the skills API's shape
    assert graft["description"] == "Live code navigation with the graft CLI." and graft["domain"] == "dev-tools"


# -- events stream ----------------------------------------------------------------

def test_outcome_of_a_finished_run(env):
    client, db, _ = env
    alive(db)
    run_id = post(client, "/api/runs", {"prompt": "a"}).json()["id"]
    for n, (ok, result) in enumerate([(True, "a"), (False, "boom"), (False, "boom")]):
        runs.append_event(db, run_id, "tool_start", {"id": f"t{n}", "tool": "Bash", "arg": "make"})
        runs.append_event(db, run_id, "tool_end", {"id": f"t{n}", "tool": "Bash", "ok": ok, "result": result})
    runs.append_event(db, run_id, "note", {"text": "Loop guard: x", "jev": "loop_fail", "alert": True})
    runs.update_run(db, run_id, status="finished", skill="brain,dream", backend="claude", model="haiku", cost_usd=0.02, input_tokens=10,
                    output_tokens=5, turns=2, started_at="2026-12-15T10:00:00.000000Z",
                    finished_at="2026-12-15T10:01:30.500000Z")
    body = client.get(f"/api/runs/{run_id}/outcome").json()
    assert body == {"id": run_id, "status": "finished", "duration_s": 90.5, "backend": "claude", "model": "haiku",
                    "cost_usd": 0.02, "input_tokens": 10, "output_tokens": 5, "turns": 2, "tool_calls": 3,
                    "tool_failures": 2, "alerts": [{"kind": "loop_fail", "text": "Loop guard: x"}],
                    "skills": ["brain", "dream"], "mode": "agent", "fallback_from": None, "change": None}


def test_outcome_of_a_failed_run_without_times(env):
    client, db, _ = env
    alive(db)
    run_id = post(client, "/api/runs", {"prompt": "a"}).json()["id"]
    runs.update_run(db, run_id, status="error", error="it broke")
    body = client.get(f"/api/runs/{run_id}/outcome").json()
    assert body["status"] == "error" and body["duration_s"] is None and body["tool_calls"] == 0
    assert body["skills"] == [] and body["alerts"] == []


def test_outcome_of_an_unknown_run(env):
    client, _, _ = env
    assert client.get("/api/runs/r-000000/outcome").status_code == 404


def test_events_stream_of_a_finished_run(env):
    client, db, _ = env
    alive(db)
    run_id = post(client, "/api/runs", {"prompt": "a"}).json()["id"]
    runs.append_event(db, run_id, "tool_start", {"id": "t1", "tool": "Bash", "arg": "ls"})
    runs.append_event(db, run_id, "tool_end", {"id": "t1", "tool": "Bash", "ok": True, "result": ""})
    runs.update_run(db, run_id, status="finished", output="done")
    events = parse_sse(client.get(f"/api/runs/{run_id}/events").text)
    assert [n for n, _ in events] == ["run", "step", "step"]
    assert events[0][1]["status"] == "finished" and events[2][1]["seq"] == 2
    after = parse_sse(client.get(f"/api/runs/{run_id}/events", params={"after": 1}).text)
    assert [d["seq"] for n, d in after if n == "step"] == [2]


# -- stop / reply / resume / restart ------------------------------------------------

def make(db, **kw):
    kw.setdefault("prompt", "do it")
    return runs.create_run(db, **kw)


def once(client, db, path, body=None):
    """The run a reply or resume queues, taken out again: the run stays the newest of its conversation, so
    the next reply to it is a reply and not a go-back."""
    run = runs.get_run(db, post(client, path, body).json()["id"])
    db.execute("DELETE FROM runs WHERE id = ?", (run.id,))
    db.commit()
    return run


def test_stop_queued_running_and_final(env):
    client, db, _ = env
    queued = make(db)
    assert post(client, f"/api/runs/{queued.id}/stop").json()["status"] == "cancelled"
    running = make(db)
    runs.update_run(db, running.id, status="running")
    assert post(client, f"/api/runs/{running.id}/stop").json()["status"] == "cancelling"
    assert post(client, f"/api/runs/{running.id}/stop").json()["status"] == "cancelling"
    done = make(db)
    runs.update_run(db, done.id, status="finished")
    r = post(client, f"/api/runs/{done.id}/stop")
    assert r.status_code == 200 and r.json()["status"] == "finished"


def test_reply_continues_the_session(env):
    client, db, _ = env
    alive(db)
    first = make(db, backend_choice="auto", conversation_id=None)
    runs.update_run(db, first.id, status="finished", backend="opencode", model="opencode/m", session_id="ses_1")
    r = post(client, f"/api/runs/{first.id}/reply", {"text": "and now the next step"})
    assert r.status_code == 201
    reply = runs.get_run(db, r.json()["id"])
    assert (reply.prompt, reply.session_id, reply.parent_run_id) == ("and now the next step", "ses_1", first.id)
    assert (reply.backend_choice, reply.model_choice) == ("opencode", "opencode/m")


def test_compact_resumes_the_claude_session_with_the_compact_prompt(env):
    client, db, _ = env
    alive(db)
    first = make(db, backend_choice="auto", model_choice="sonnet", mode="ask")
    runs.update_run(db, first.id, status="finished", backend="claude", model="sonnet", session_id="abc-1")
    r = post(client, f"/api/runs/{first.id}/compact")
    assert r.status_code == 201
    compact = runs.get_run(db, r.json()["id"])
    assert (compact.prompt, compact.session_id, compact.parent_run_id, compact.skill) == ("/compact", "abc-1", first.id, None)
    assert (compact.backend_choice, compact.model_choice, compact.mode, compact.follow_up) == ("claude", "sonnet", "ask", True)
    assert compact.attachment_list() == []


def test_compact_is_refused_with_a_reason_and_queues_nothing(env):
    client, db, _ = env
    alive(db)
    assert post(client, "/api/runs/nope/compact").status_code == 404
    running = make(db, backend_choice="claude")
    runs.update_run(db, running.id, status="running", backend="claude", session_id="abc-1")
    nosession = make(db, backend_choice="claude")
    runs.update_run(db, nosession.id, status="finished", backend="claude")
    opencode = make(db, backend_choice="opencode")
    runs.update_run(db, opencode.id, status="finished", backend="opencode", session_id="abc-2")
    foreign = make(db, backend_choice="claude")
    runs.update_run(db, foreign.id, status="finished", backend="claude", session_id="ses_1")
    before = len(runs.list_runs(db))
    for run, why in ((running, "Wait for the run to finish"), (nosession, "no agent session"),
                     (opencode, "Only a Claude conversation"), (foreign, "Only a Claude conversation")):
        r = post(client, f"/api/runs/{run.id}/compact")
        assert r.status_code == 409 and why in r.json()["error"], (run.id, r.text)
    assert len(runs.list_runs(db)) == before


def test_reply_can_pick_another_model_or_backend(env):
    client, db, _ = env
    alive(db)
    first = make(db, backend_choice="claude", model_choice="sonnet")
    runs.update_run(db, first.id, status="error", error="boom", backend="claude", model="sonnet", session_id="abc-1")
    same = once(client, db, f"/api/runs/{first.id}/reply", {"text": "go", "model": "opus"})
    assert (same.backend_choice, same.model_choice, same.session_id) == ("claude", "opus", "abc-1")
    other = once(client, db, f"/api/runs/{first.id}/resume", {"backend": "opencode"})
    assert (other.backend_choice, other.model_choice, other.parent_run_id) == ("opencode", None, first.id)
    for bad in ({"model": "-x"}, {"model": 5}, {"backend": "gemini"}):
        assert post(client, f"/api/runs/{first.id}/reply", {"text": "go", **bad}).status_code == 400
        assert post(client, f"/api/runs/{first.id}/resume", bad).status_code == 400


def test_another_backend_gets_no_session_except_claude_and_ollama(env):
    client, db, _ = env
    alive(db)
    first = make(db, backend_choice="claude")
    runs.update_run(db, first.id, status="finished", backend="claude", session_id="abc-1")
    codex = once(client, db, f"/api/runs/{first.id}/reply", {"text": "go", "backend": "codex"})
    assert (codex.backend_choice, codex.session_id, codex.parent_run_id) == ("codex", None, first.id)
    ollama = once(client, db, f"/api/runs/{first.id}/reply", {"text": "go", "backend": "ollama"})
    assert (ollama.backend_choice, ollama.session_id) == ("ollama", "abc-1")
    same = once(client, db, f"/api/runs/{first.id}/reply", {"text": "go", "backend": "claude"})
    assert same.session_id == "abc-1"


def test_auto_never_drops_the_session_and_same_backend_keeps_the_model(env):
    client, db, _ = env
    alive(db)
    first = make(db, backend_choice="claude", model_choice="sonnet")
    runs.update_run(db, first.id, status="finished", backend="claude", model="opus", session_id="abc-1")
    auto = once(client, db, f"/api/runs/{first.id}/reply", {"text": "go", "backend": "auto"})
    assert (auto.backend_choice, auto.session_id, auto.follow_up) == ("auto", "abc-1", 1)
    same = once(client, db, f"/api/runs/{first.id}/reply", {"text": "go", "backend": "claude"})
    assert (same.backend_choice, same.model_choice) == ("claude", "opus")


def test_a_sessionless_run_can_be_continued_on_another_agent_only(env):
    client, db, _ = env
    alive(db)
    failed = make(db, backend_choice="opencode")
    runs.update_run(db, failed.id, status="error", error="boom", backend="opencode")
    for action, body in (("reply", {"text": "go"}), ("resume", {})):
        assert post(client, f"/api/runs/{failed.id}/{action}", body).status_code == 409
        assert post(client, f"/api/runs/{failed.id}/{action}", {**body, "backend": "auto"}).status_code == 409
        r = post(client, f"/api/runs/{failed.id}/{action}", {**body, "backend": "claude"})
        assert r.status_code == 201
        new = runs.get_run(db, r.json()["id"])
        assert (new.backend_choice, new.session_id, new.follow_up) == ("claude", None, 1)
        db.execute("DELETE FROM runs WHERE id = ?", (new.id,))  # the failed run is the newest again
        db.commit()


def test_reply_and_resume_carry_skills(env):
    client, db, _ = env
    alive(db)
    first = make(db, backend_choice="claude", skill="graft")
    runs.update_run(db, first.id, status="finished", backend="claude", session_id="abc-1")
    plain = once(client, db, f"/api/runs/{first.id}/reply", {"text": "go"})
    assert plain.skill is None  # the first run's skills are not repeated
    two = once(client, db, f"/api/runs/{first.id}/reply", {"text": "go", "skills": [" graft ", "graft"]})
    assert two.skill == "graft"
    runs.update_run(db, first.id, status="error", error="boom")
    again = once(client, db, f"/api/runs/{first.id}/resume", {"skills": ["graft"]})
    assert again.skill == "graft"
    for bad in ({"skills": ["no-such-skill"]}, {"skills": ["graft"] * 2 + [f"s{i}" for i in range(5)]}, {"skills": "graft"}):
        assert post(client, f"/api/runs/{first.id}/reply", {"text": "go", **bad}).status_code == 400
        assert post(client, f"/api/runs/{first.id}/resume", bad).status_code == 400
    unknown = post(client, f"/api/runs/{first.id}/resume", {"skills": ["no-such-skill"]}).json()["error"]
    assert unknown == "there is no skill called 'no-such-skill'"


def test_reply_and_resume_can_switch_the_mode(env, tmp_path):
    client, db, cfg = env
    alive(db)
    first = make(db, backend_choice="claude", mode="ask")
    runs.update_run(db, first.id, status="finished", backend="claude", session_id="abc-1")
    kept = once(client, db, f"/api/runs/{first.id}/reply", {"text": "go"})
    assert kept.mode == "ask"
    runs.update_run(db, first.id, status="error", error="boom")
    again = once(client, db, f"/api/runs/{first.id}/resume", {"mode": "agent"})
    assert again.mode == "agent"
    bad = post(client, f"/api/runs/{first.id}/resume", {"mode": "plan"})
    assert (bad.status_code, bad.json()["error"]) == (400, "mode must be agent or ask")
    runs.update_run(db, first.id, status="finished")
    work = runs.get_run(db, post(client, f"/api/runs/{first.id}/reply", {"text": "go", "mode": "agent"}).json()["id"])
    assert work.mode == "agent"
    argv, _ = agent_command(work, "claude", cfg, tmp_path)
    assert argv[argv.index("--permission-mode") + 1] == "bypassPermissions"
    runs.update_run(db, work.id, status="finished", backend="claude", session_id="abc-2")
    ask = once(client, db, f"/api/runs/{work.id}/reply", {"text": "go", "mode": "ask"})
    assert ask.mode == "ask"
    assert post(client, f"/api/runs/{first.id}/reply", {"text": "go", "mode": "plan"}).status_code == 400


def test_restart_is_not_a_follow_up(env):
    client, db, _ = env
    alive(db)
    done = make(db)
    runs.update_run(db, done.id, status="finished", session_id="ses_1")
    new = runs.get_run(db, post(client, f"/api/runs/{done.id}/restart").json()["id"])
    assert new.parent_run_id == done.id and new.follow_up == 0


def test_a_pinned_machine_refuses_a_reply_on_another_backend(cfg):
    client, db = pinned_client(cfg, "cursor")
    with client:
        alive(db)
        first = make(db, backend_choice="cursor")
        runs.update_run(db, first.id, status="finished", backend="cursor", session_id="abc-1")
        r = post(client, f"/api/runs/{first.id}/reply", {"text": "go", "backend": "claude"})
        assert r.status_code == 400 and "every agent on cursor" in r.json()["error"]


def test_a_reply_to_a_running_run_stops_it_and_continues_the_session(env):
    """An agent that asked its question can stay alive (a background command it left): the owner's reply
    must not have to wait for that."""
    client, db, _ = env
    alive(db)
    running = make(db)
    runs.update_run(db, running.id, status="running", session_id="s", backend="claude", model="haiku")
    r = post(client, f"/api/runs/{running.id}/reply", {"text": "yes, remove it"})
    assert r.status_code == 201
    assert runs.get_run(db, running.id).status == "cancelling"
    nxt = runs.get_run(db, r.json()["id"])
    assert (nxt.status, nxt.prompt, nxt.session_id, nxt.parent_run_id) == ("queued", "yes, remove it", "s", running.id)
    assert runs.claim_next(db, 1) is None  # not before the stopped run is over: one agent per session
    runs.update_run(db, running.id, status="cancelled")
    assert runs.claim_next(db, 1).id == nxt.id


def test_reply_needs_a_session_and_a_final_run(env):
    client, db, _ = env
    alive(db)
    no_session = make(db)
    runs.update_run(db, no_session.id, status="error", backend="opencode")
    r = post(client, f"/api/runs/{no_session.id}/reply", {"text": "go on"})
    assert r.status_code == 409
    assert r.json()["error"] == "This run has no agent session to continue. Restart it instead."
    running = make(db)
    runs.update_run(db, running.id, status="running")  # too early: the agent has not reported a session yet
    r = post(client, f"/api/runs/{running.id}/reply", {"text": "go on"})
    assert r.status_code == 409 and "stop it first" in r.json()["error"]
    done = make(db)
    runs.update_run(db, done.id, status="finished", session_id="s", backend="claude", model="haiku")
    assert post(client, f"/api/runs/{done.id}/reply", {"text": " "}).status_code == 400


def test_resume_after_an_error(env):
    client, db, _ = env
    alive(db)
    failed = make(db)
    runs.update_run(db, failed.id, status="error", error="Stopped after 30 min.", backend="claude",
                    model="haiku", session_id="sess-9")
    r = post(client, f"/api/runs/{failed.id}/resume", {"text": "skip the tests"})
    resumed = runs.get_run(db, r.json()["id"])
    assert resumed.prompt == ("The previous attempt stopped: Stopped after 30 min. Continue from where it "
                              "stopped; do not repeat finished steps.\n\nskip the tests")
    assert (resumed.session_id, resumed.backend_choice, resumed.parent_run_id) == ("sess-9", "claude", failed.id)
    finished = make(db)
    runs.update_run(db, finished.id, status="finished", session_id="s", backend="claude")
    assert post(client, f"/api/runs/{finished.id}/resume").status_code == 409


def test_restart_copies_settings_without_session(env, tmp_path):
    client, db, _ = env
    alive(db)
    (tmp_path / "shot.png").write_bytes(b"x")
    shot = {"id": "a" * 16, "name": "shot.png", "kind": "image", "size": 9, "path": str(tmp_path / "shot.png")}
    old = make(db, prompt="tidy", skill="graft", mode="ask", backend_choice="auto", model_choice="opencode/x",
               workspace=str(tmp_path), conversation_id=None, attachments=[shot])
    runs.update_run(db, old.id, status="error", session_id="ses_1", backend="opencode")
    new = runs.get_run(db, post(client, f"/api/runs/{old.id}/restart").json()["id"])
    assert (new.prompt, new.skill, new.mode, new.backend_choice, new.model_choice, new.workspace) == (
        "tidy", "graft", "ask", "auto", "opencode/x", str(tmp_path))
    assert new.session_id is None and new.parent_run_id == old.id and new.status == "queued"
    assert new.attachment_list() == [shot]
    running = make(db)
    runs.update_run(db, running.id, status="running")
    assert post(client, f"/api/runs/{running.id}/restart").status_code == 409


def test_actions_on_unknown_run_404(env):
    client, _, _ = env
    for action in ("stop", "reply", "resume", "restart"):
        assert post(client, f"/api/runs/r-000000/{action}", {"text": "x"}).status_code == 404


# -- chat ---------------------------------------------------------------------------

SKILLS = {"graft", "health-check"}


@pytest.mark.parametrize("text,expected", [
    ("start a run: tidy my downloads", ("tidy my downloads", None)),
    ("Start a run, check the disk", ("check the disk", None)),
    ("/run count to ten", ("count to ten", None)),
    ("run the health-check skill", ("Do what the skill describes.", "health-check")),
    ("Run the graft skill: map the repo", ("map the repo", "graft")),
    ("/graft who calls run_turn", ("who calls run_turn", "graft")),
    ("/health-check", ("Do what the skill describes.", "health-check")),
    ("how do I run a backup?", None),
    ("what did we run yesterday", None),
    ("run the unknown skill", None),
    ("/unknown thing", None),
    ("start a run", None),
])
def test_run_request_wording(text, expected):
    assert run_request(text, SKILLS) == expected


def test_run_button_starts_a_run(env):
    client, db, _ = env
    alive(db)
    events = parse_sse(post(client, "/api/chat", {"text": "tidy my downloads", "run": True}).text)
    assert [n for n, _ in events] == ["conversation", "route", "receipt", "token", "done"]
    receipt = dict(events)["receipt"]
    run = runs.get_run(db, receipt["id"])
    assert receipt["kind"] == "run" and receipt["backend"] == "opencode"
    assert run.prompt == "tidy my downloads" and run.conversation_id == dict(events)["conversation"]["id"]
    assert dict(events)["token"]["text"] == f"Started run {run.id} on opencode."
    turn = db.execute("SELECT * FROM turns").fetchone()
    assert turn["route"] == "run" and json.loads(turn["timings"]) == {"run_id": run.id}


def test_run_button_with_wording_uses_the_parsed_prompt(env):
    client, db, _ = env
    alive(db)
    events = parse_sse(post(client, "/api/chat", {"text": "/graft map the repo", "run": True}).text)
    run = runs.get_run(db, dict(events)["receipt"]["id"])
    assert (run.prompt, run.skill) == ("map the repo", "graft")


def test_run_button_with_runner_down(env):
    client, db, _ = env
    events = parse_sse(post(client, "/api/chat", {"text": "tidy", "run": True}).text)
    assert "receipt" not in [n for n, _ in events]
    assert dict(events)["token"]["text"] == "Not started: NOVA's runner is not running. Start it with: uv run nova runner"
    assert runs.list_runs(db) == []


def test_typed_wording_asks_first(env):
    client, db, _ = env
    alive(db)
    events = parse_sse(post(client, "/api/chat", {"text": "start a run: tidy my downloads"}).text)
    said = "Start a run: tidy my downloads. Go ahead?"
    # the read-back waits in its conversation for a yes (hands-free phase 1), so the conversation exists now
    assert events[1:] == [("route", {"route": "confirm-run"}),
                          ("confirm", {"kind": "run", "prompt": "tidy my downloads", "skill": None, "text": said}),
                          ("token", {"text": said}), ("done", {})]
    assert events[0][0] == "conversation" and runs.list_runs(db) == []


def test_ordinary_question_mentioning_run_is_a_question(env):
    client, db, _ = env
    alive(db)
    events = parse_sse(post(client, "/api/chat", {"text": "how do I run a backup?"}).text)
    assert dict(events)["route"]["route"] in ("chat", "smalltalk")


def test_just_answer_skips_the_run_wording(env):
    client, db, _ = env
    alive(db)
    events = parse_sse(post(client, "/api/chat", {"text": "start a run: tidy my downloads", "answer": True}).text)
    assert dict(events)["route"]["route"] in ("chat", "smalltalk")
    assert runs.list_runs(db) == []


# -- /api/agent/trigger: a run by skill, for the memory pass and other scripts -----------

TRIGGER = {"skillNames": ["graft"], "runName": "graft", "input": "map the repo",
           "model": "opencode/deepseek-v4.1-flash-free", "agent_backend": "auto", "auto_finish": True}


def trigger(client, body, token="t0ken"):
    headers = {"X-Nova-Token": token} if token else {}
    return client.post("/api/agent/trigger", json=body, headers=headers)


def test_trigger_queues_a_run_and_answers_with_its_id(env):
    client, db, cfg = env
    cfg.token_path.write_text("t0ken\n")
    alive(db)
    r = trigger(client, TRIGGER)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    [(name, data)] = parse_sse(r.text)
    assert name == "queued"
    run = runs.get_run(db, data["runId"])
    assert (run.skill, run.prompt, run.model_choice, run.backend_choice) == (
        "graft", "map the repo", "opencode/deepseek-v4.1-flash-free", "auto")
    assert run.source == "script"


def test_trigger_without_a_skill(env):
    client, db, cfg = env
    cfg.token_path.write_text("t0ken")
    alive(db)
    r = trigger(client, {"input": "just do it", "model": "auto"})
    [(_, data)] = parse_sse(r.text)
    run = runs.get_run(db, data["runId"])
    assert run.skill is None and run.model_choice is None


@pytest.mark.parametrize("token", [None, "wrong"])
def test_trigger_needs_the_token(env, token):
    client, db, cfg = env
    cfg.token_path.write_text("t0ken")
    alive(db)
    assert trigger(client, TRIGGER, token=token).status_code == 401
    assert runs.list_runs(db) == []


@pytest.mark.parametrize("change", [
    {"skillNames": ["no-such-skill"]}, {"input": "  "}, {"model": "--help"}, {"skillNames": "graft"},
])
def test_trigger_refuses_bad_requests(env, change):
    client, db, cfg = env
    cfg.token_path.write_text("t0ken")
    alive(db)
    r = trigger(client, {**TRIGGER, **change})
    assert r.status_code == 400 and "error" in r.json()
    assert runs.list_runs(db) == []


# -- attachments ---------------------------------------------------------------

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


def upload(client, name, data: bytes):
    import base64
    return post(client, "/api/uploads", {"name": name, "data": base64.b64encode(data).decode()})


def test_upload_then_attach(env):
    client, db, cfg = env
    alive(db)
    r = upload(client, "shot.png", PNG)
    assert r.status_code == 201
    meta = r.json()
    assert meta["kind"] == "image" and meta["name"] == "shot.png" and meta["size"] == len(PNG)
    assert "path" not in meta  # the page has no use for host paths
    note = upload(client, "notes.md", b"hello\n").json()
    r = post(client, "/api/runs", {"prompt": "look", "attachments": [meta["id"], note["id"]]})
    assert r.status_code == 201
    body = r.json()
    assert [a["name"] for a in body["attachments"]] == ["shot.png", "notes.md"]
    run = runs.get_run(db, body["id"])
    assert run.attachment_list()[0]["path"] == str(cfg.uploads_dir / meta["id"] / "shot.png")
    got = client.get(f"/api/uploads/{meta['id']}")
    assert got.status_code == 200 and got.content == PNG and got.headers["content-type"] == "image/png"
    text = client.get(f"/api/uploads/{note['id']}")
    assert text.headers["content-type"].startswith("text/plain") and text.text == "hello\n"


def test_upload_refusals(env):
    client, db, _ = env
    assert upload(client, "a.zip", b"PK\x03\x04\0\0").json()["error"] == "NOVA can attach text, images and PDFs."
    assert post(client, "/api/uploads", {"name": "x", "data": "not base64!!"}).status_code == 400
    assert post(client, "/api/uploads", {"data": "aGk="}).status_code == 400
    r = client.post("/api/uploads", content=b"x" * 100, headers={"content-type": "application/json",
                                                                 "content-length": str(15 * 1024 * 1024)})
    assert r.status_code == 413
    assert client.get("/api/uploads/0123456789abcdef").status_code == 404
    assert client.get("/api/uploads/..%2f..%2fetc").status_code == 404


def test_run_refuses_unknown_or_too_many_attachments(env):
    client, db, _ = env
    alive(db)
    r = post(client, "/api/runs", {"prompt": "x", "attachments": ["0123456789abcdef"]})
    assert r.status_code == 400 and "no longer there" in r.json()["error"]
    ids = [upload(client, f"{i}.txt", b"t").json()["id"] for i in range(11)]
    r = post(client, "/api/runs", {"prompt": "x", "attachments": ids})
    assert r.status_code == 400 and "10 files" in r.json()["error"]
    assert post(client, "/api/runs", {"prompt": "x", "attachments": "nope"}).status_code == 400
    assert runs.list_runs(db) == []


def test_reply_and_resume_take_attachments(env):
    client, db, cfg = env
    alive(db)
    first = make(db, backend_choice="claude")
    runs.update_run(db, first.id, status="finished", backend="claude", session_id="s1")
    shot = upload(client, "shot.png", PNG).json()["id"]
    body = post(client, f"/api/runs/{first.id}/reply", {"text": "like this", "attachments": [shot]}).json()
    assert [a["name"] for a in body["attachments"]] == ["shot.png"]
    reply = runs.get_run(db, body["id"])
    assert reply.session_id == "s1" and reply.attachment_list()[0]["path"] == str(cfg.uploads_dir / shot / "shot.png")
    runs.update_run(db, reply.id, status="error", session_id="s1")
    note = upload(client, "n.md", b"n").json()["id"]
    resumed = post(client, f"/api/runs/{reply.id}/resume", {"attachments": [note]}).json()
    assert [a["name"] for a in resumed["attachments"]] == ["n.md"]  # its own files, not the reply's again


def test_a_reply_with_a_bad_attachment_does_not_stop_the_run(env):
    client, db, _ = env
    alive(db)
    first = make(db, backend_choice="claude")
    runs.update_run(db, first.id, status="running", backend="claude", session_id="s1")
    r = post(client, f"/api/runs/{first.id}/reply", {"text": "x", "attachments": ["0123456789abcdef"]})
    assert r.status_code == 400 and "no longer there" in r.json()["error"]
    assert runs.get_run(db, first.id).status == "running" and len(runs.list_runs(db)) == 1


def test_remove_an_upload_unless_a_run_uses_it(env):
    client, db, cfg = env
    alive(db)
    loose = upload(client, "a.txt", b"a").json()
    used = upload(client, "b.txt", b"b").json()
    post(client, "/api/runs", {"prompt": "x", "attachments": [used["id"]]})
    assert client.delete(f"/api/uploads/{loose['id']}").status_code == 204
    assert not (cfg.uploads_dir / loose["id"]).exists()
    r = client.delete(f"/api/uploads/{used['id']}")
    assert r.status_code == 409 and r.json()["error"] == "A run uses this file, so it stays."
    assert client.delete(f"/api/uploads/{loose['id']}").status_code == 404


def test_restart_refuses_when_its_files_were_cleaned_up(env):
    client, db, cfg = env
    alive(db)
    meta = upload(client, "a.png", PNG).json()
    old = runs.get_run(db, post(client, "/api/runs", {"prompt": "x", "attachments": [meta["id"]]}).json()["id"])
    runs.update_run(db, old.id, status="finished")
    import shutil
    shutil.rmtree(cfg.uploads_dir / meta["id"])
    r = post(client, f"/api/runs/{old.id}/restart")
    assert r.status_code == 409
    assert r.json()["error"] == ("The files attached to this run were cleaned up 14 days after it last ran. "
                                 "Start a new run and attach them again.")


def test_runs_carry_jev_alerts(env):
    client, db, _ = env
    run = runs.create_run(db, prompt="tidy branches")
    quiet = runs.create_run(db, prompt="other")
    runs.append_event(db, run.id, "note", {"text": "Jev: an easy task (0.90), free opencode as usual.", "jev": "small"})
    runs.append_event(db, run.id, "note", {"text": "Jev: this run is waiting for you.", "jev": "needs_you", "alert": True})
    listed = {r["id"]: r for r in client.get("/api/runs").json()}
    assert listed[run.id]["alerts"] == [{"kind": "needs_you", "text": "Jev: this run is waiting for you."}]
    assert listed[quiet.id]["alerts"] == []
    assert client.get(f"/api/runs/{run.id}").json()["run"]["alerts"][0]["kind"] == "needs_you"


MEAL_CONFIRM = {"prompt": "Co na obiad dziś?", "skill": "kitchen-meals",
                "note": "Meal requests go to a run with the Lidl tools, so suggestions come from real recipes.",
                "bypass": "Start with chat: to ask the local chat instead."}


def test_meal_request_proposes_a_kitchen_run(env):
    client, db, _ = env
    alive(db)
    events = parse_sse(post(client, "/api/chat", {"text": "Co na obiad dziś?"}).text)
    assert events == [("route", {"route": "confirm-run"}), ("confirm", MEAL_CONFIRM)]
    assert runs.list_runs(db) == [] and db.execute("SELECT count(*) FROM turns").fetchone()[0] == 0
    # Start on the proposal card sends the skill it showed
    started = parse_sse(post(client, "/api/chat", {"text": "Co na obiad dziś?", "run": True,
                                                   "skill": "kitchen-meals"}).text)
    run = runs.get_run(db, dict(started)["receipt"]["id"])
    assert (run.prompt, run.skill) == ("Co na obiad dziś?", "kitchen-meals")


def test_run_body_skill_is_only_the_meal_skill(env):
    client, db, _ = env
    alive(db)
    events = parse_sse(post(client, "/api/chat", {"text": "tidy my downloads", "run": True, "skill": "graft"}).text)
    assert runs.get_run(db, dict(events)["receipt"]["id"]).skill is None
    bad = post(client, "/api/chat", {"text": "co na obiad", "run": True, "skill": 5})
    assert bad.status_code == 400 and "skill" in bad.json()["error"]


def test_meal_request_just_answer_and_chat_bypass_use_the_model(env):
    client, db, _ = env
    alive(db)
    for body in ({"text": "Co na obiad dziś?", "answer": True}, {"text": "chat: co na obiad dziś?"}):
        events = parse_sse(post(client, "/api/chat", body).text)
        assert dict(events)["route"]["route"] in ("chat", "smalltalk") and "token" in dict(events)
    questions = [r["question"] for r in db.execute("SELECT question FROM turns ORDER BY id")]
    assert questions == ["Co na obiad dziś?", "co na obiad dziś?"] and runs.list_runs(db) == []


def test_run_button_with_meal_wording_attaches_no_skill(env):
    client, db, _ = env
    alive(db)
    events = parse_sse(post(client, "/api/chat", {"text": "co na obiad", "run": True}).text)
    run = runs.get_run(db, dict(events)["receipt"]["id"])
    assert (run.prompt, run.skill) == ("co na obiad", None)


def test_run_button_strips_the_chat_prefix(env):
    client, db, _ = env
    alive(db)
    events = parse_sse(post(client, "/api/chat", {"text": "chat: tidy my downloads", "run": True}).text)
    run = runs.get_run(db, dict(events)["receipt"]["id"])
    assert (run.prompt, run.skill) == ("tidy my downloads", None)


@pytest.mark.parametrize("text", ["chat:", "  Chat:   ", "/chat", "/chat  "])
def test_bare_chat_prefix_is_an_empty_message(env, text):
    client, db, _ = env
    r = post(client, "/api/chat", {"text": text})
    assert r.status_code == 400 and r.json()["error"] == "text is required"
    assert db.execute("SELECT count(*) FROM turns").fetchone()[0] == 0


def pinned_client(cfg, pin):
    from dataclasses import replace
    cfg = replace(cfg, runs_pin=pin)
    cfg.ui_dist.mkdir(parents=True, exist_ok=True)
    (cfg.ui_dist / "index.html").write_text("<!doctype html><div id=\"root\"></div>")
    return TestClient(create_app(cfg, shelf=ApiShelf(FakeBrain()), outbound=Outbound()), base_url=BASE), open_db(cfg.db_path)


def test_cursor_and_codex_can_be_chosen(env):
    client, db, _ = env
    alive(db)
    for backend in ("cursor", "codex"):
        r = post(client, "/api/runs", {"prompt": "hi", "backend": backend})
        assert r.status_code == 201 and r.json()["backend_choice"] == backend
    assert post(client, "/api/runs", {"prompt": "hi", "backend": "gemini"}).status_code == 400


def test_a_pinned_machine_refuses_another_backend_and_says_so(cfg):
    client, db = pinned_client(cfg, "cursor")
    with client:
        alive(db)
        info = client.get("/api/runner").json()
        assert info["pin"] == "cursor" and info["default_backend"] == "cursor"
        refused = post(client, "/api/runs", {"prompt": "hi", "backend": "claude"})
        assert refused.status_code == 400 and refused.json()["error"] == "this machine runs every agent on cursor"
        assert post(client, "/api/runs", {"prompt": "hi", "backend": "auto"}).status_code == 201
        assert post(client, "/api/runs", {"prompt": "hi", "backend": "cursor"}).status_code == 201
        schedule = post(client, "/api/schedules", {"prompt": "x", "cron": "0 9 * * *", "backend": "codex"})
        assert schedule.status_code == 400 and "every agent on cursor" in schedule.json()["error"]


# -- finding and continuing a past session ----------------------------------------------

def test_sessions_endpoint_finds_old_runs_past_the_list(env):
    client, db, cfg = env
    old = make(db, prompt="tune the wake word threshold")
    runs.update_run(db, old.id, status="finished", backend="claude", session_id="2f1c9a6e-1111-4222-8333-444455556666")
    for n in range(101):
        make(db, prompt=f"filler {n}")
    assert old.id not in {r["id"] for r in client.get("/api/runs").json()}
    found = client.get("/api/runs/sessions", params={"q": "wake word"}).json()
    assert [s["latest"]["id"] for s in found] == [old.id]
    assert found[0]["runs"] == 1 and "wake word" in found[0]["snippet"]
    assert found[0]["latest"]["terminal_command"].endswith("--resume 2f1c9a6e-1111-4222-8333-444455556666")
    assert client.get("/api/runs/sessions", params={"limit": 0}).status_code == 200


def test_terminal_command_per_agent(env, tmp_path):
    client, db, cfg = env
    folder = tmp_path / "my project"
    folder.mkdir()
    cases = {"claude": ("2f1c9a6e-1111-4222-8333-444455556666", "--resume"), "opencode": ("ses_9", "--session"),
             "cursor": ("c-1", "--resume"), "codex": ("x-1", "resume")}
    for backend, (sid, flag) in cases.items():
        run = make(db, workspace=str(folder))
        runs.update_run(db, run.id, status="finished", backend=backend, session_id=sid)
        line = client.get(f"/api/runs/{run.id}").json()["run"]["terminal_command"]
        assert line.startswith(f"cd '{folder}' && ") and line.endswith(f" {flag} {sid}"), line


def test_no_terminal_command_without_a_usable_session(env, tmp_path):
    client, db, _ = env
    cases = [("claude", None, None), ("local", "s1", None), ("ollama", "s1", None),
             ("opencode", "not-an-opencode-id", None), ("claude", "--evil", None),
             ("claude", "s1", str(tmp_path / "gone"))]
    for backend, sid, workspace in cases:
        run = make(db, workspace=workspace)
        runs.update_run(db, run.id, status="finished", backend=backend, session_id=sid)
        assert client.get(f"/api/runs/{run.id}").json()["run"]["terminal_command"] is None, (backend, sid)


# -- cleaning up runs -------------------------------------------------------------------------

def test_delete_automated_runs_with_a_dry_run_first(env):
    client, db, cfg = env
    mine, chore = make(db), make(db, source="schedule")
    busy = make(db, source="check")
    for run in (mine, chore):
        runs.update_run(db, run.id, status="finished")
    (cfg.runs_dir / chore.id).mkdir(parents=True)
    (cfg.runs_dir / chore.id / "prompt").write_text("p")
    dry = post(client, "/api/runs/delete", {"scope": "automated", "dry_run": True}).json()
    assert dry == {"deleted": 0, "would_delete": 1, "kept": [{"id": busy.id, "why": "it has not finished"}], "ids": []}
    assert runs.get_run(db, chore.id) is not None
    done = post(client, "/api/runs/delete", {"scope": "automated"}).json()
    assert done["deleted"] == 1 and done["ids"] == [chore.id] and runs.get_run(db, chore.id) is None and runs.get_run(db, mine.id) is not None
    assert not (cfg.runs_dir / chore.id).exists()


def test_delete_selected_runs_and_bad_requests(env):
    client, db, _ = env
    a, b = make(db), make(db)
    for run in (a, b):
        runs.update_run(db, run.id, status="error")
    assert post(client, "/api/runs/delete", {"ids": [a.id]}).json()["deleted"] == 1
    assert runs.get_run(db, b.id) is not None
    for body in ({}, {"scope": "everything"}, {"ids": []}, {"ids": [1]}, {"ids": "x"}):
        assert post(client, "/api/runs/delete", body).status_code == 400, body


def test_sources_of_new_runs(env):
    client, db, _ = env
    alive(db)
    assert post(client, "/api/runs", {"prompt": "x"}).json()["source"] == "you"
    assert post(client, "/api/runs", {"prompt": "x", "source": "check"}).json()["source"] == "check"
    assert post(client, "/api/runs", {"prompt": "x", "source": "schedule"}).status_code == 400


def test_reply_resume_and_restart_keep_the_runs_source(env):
    client, db, _ = env
    alive(db)
    chore = make(db, source="schedule")
    runs.update_run(db, chore.id, status="finished", backend="opencode", session_id="ses_1")
    reply = once(client, db, f"/api/runs/{chore.id}/reply", {"text": "more"}).as_dict()
    restart = post(client, f"/api/runs/{chore.id}/restart").json()
    assert reply["source"] == restart["source"] == "schedule"


# -- workspaces and threads ---------------------------------------------------------------

def test_workspaces_route_lists_run_json_and_folders_can_be_added_and_removed(env, tmp_path):
    client, db, cfg = env
    folder = tmp_path / "proj"
    folder.mkdir()
    run = make(db, workspace=str(folder))
    listing = client.get("/api/runs/workspaces").json()["workspaces"]
    assert [w["key"] for w in listing] == [f"folder:{folder}"]
    latest = listing[0]["sessions"][0]["latest"]
    assert latest["id"] == run.id and "terminal_command" in latest and listing[0]["more"] == 0

    empty = tmp_path / "empty"
    empty.mkdir()
    for _ in range(2):
        added = post(client, "/api/runs/workspaces", {"path": str(empty)})
        assert added.status_code == 200
    assert [w["name"] for w in added.json()["workspaces"]] == ["proj", "empty"]
    # saved, and the database left free for the runner (another connection sees it and can write)
    assert db.execute("SELECT count(*) FROM run_workspaces").fetchone()[0] == 1
    make(db, workspace=str(folder))
    gone = client.request("DELETE", "/api/runs/workspaces", json={"path": str(empty)})
    assert [w["name"] for w in gone.json()["workspaces"]] == ["proj"]
    assert db.execute("SELECT count(*) FROM run_workspaces").fetchone()[0] == 0
    post(client, "/api/runs/workspaces", {"path": str(empty)})
    assert len(client.delete("/api/runs/workspaces", params={"path": str(empty)}).json()["workspaces"]) == 1
    # a folder that has conversations stays after removing it
    assert len(client.request("DELETE", "/api/runs/workspaces", json={"path": str(folder)}).json()["workspaces"]) == 1


def test_adding_a_workspace_checks_the_path(env, tmp_path):
    client, _, _ = env
    (tmp_path / "file").write_text("x")
    for bad in (None, 5, "", "relative/dir", str(tmp_path / "missing"), str(tmp_path / "file")):
        r = post(client, "/api/runs/workspaces", {"path": bad})
        assert r.status_code == 400 and r.json()["error"]


def test_session_route_returns_the_thread_and_its_workspace(env, tmp_path):
    client, db, _ = env
    first = make(db, source="schedule")
    runs.update_run(db, first.id, status="finished")
    reply = make(db, parent_run_id=first.id, prompt="more")
    other = make(db)
    body = client.get(f"/api/runs/sessions/{reply.id}").json()
    assert (body["session"], body["workspace"]) == (first.id, "automated")
    assert [r["id"] for r in body["runs"]] == [first.id, reply.id] and "terminal_command" in body["runs"][0]
    assert client.get(f"/api/runs/sessions/{other.id}").json()["workspace"].startswith("folder:")
    assert client.get("/api/runs/sessions/r-ffffff").status_code == 404


def test_fixed_run_routes_are_not_shadowed(env):
    client, db, _ = env
    make(db, prompt="wake word")
    assert client.get("/api/runs/sessions", params={"q": "wake"}).json()[0]["title"] == "wake word"
    assert "workspaces" in client.get("/api/runs/workspaces").json()


def test_context_of_a_conversation(env):
    client, db, _ = env
    first = make(db, prompt="x" * 40)
    runs.update_run(db, first.id, status="finished", backend="claude", model="m", session_id="s", input_tokens=7)
    runs.append_event(db, first.id, "usage", {"input": 100, "cache_read": 20, "cache_write": 0, "output": 5})
    runs.append_event(db, first.id, "usage", {"limit": 1000})
    r = client.get(f"/api/runs/{first.id}/context")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert (body["used"], body["limit"], body["model"]) == (120, 1000, "m")
    assert body["tokens"] == {"input": 120, "output": 0, "cache_read": 20}  # the recorded call, its cache reads included
    assert body["parts"][0] == {"label": "Your messages", "tokens": 10, "count": 1}
    assert client.get("/api/runs/r-000000/context").status_code == 404


def test_transcript_of_a_conversation(env):
    client, db, cfg = env
    run = make(db, prompt="x")
    assert client.get("/api/runs/r-000000/transcript").status_code == 404
    runs.update_run(db, run.id, status="finished", backend="opencode", session_id="ses_1")
    body = client.get(f"/api/runs/{run.id}/transcript").json()
    assert body["available"] is False and "Only Claude" in body["reason"]
    runs.update_run(db, run.id, backend="claude", session_id="sess1")
    r = client.get(f"/api/runs/{run.id}/transcript")
    assert r.json() == {"available": False, "reason": "The session file is no longer on this machine."}
    folder = cfg.claude_projects / "-some-folder"
    folder.mkdir(parents=True)
    rows = [{"type": "user", "message": {"role": "user", "content": "hi"}},
            {"type": "assistant", "message": {"role": "assistant", "content": "y" * 5000}}]
    (folder / "sess1.jsonl").write_text("\n".join(json.dumps(x) for x in rows))
    r = client.get(f"/api/runs/{run.id}/transcript")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert (body["available"], body["compactions"], body["chars"]) == (True, 0, 5002)
    assert [i["kind"] for i in body["items"]] == ["text", "text"] and body["items"][1]["cut"] is True
    assert str(cfg.claude_projects) not in r.text
    one = client.get(f"/api/runs/{run.id}/transcript", params={"item": 1}).json()
    assert one == {"n": 1, "text": "y" * 5000, "chars": 5000, "cut": False}
    assert client.get(f"/api/runs/{run.id}/transcript", params={"item": 2}).status_code == 404
    assert (body["earlier"], client.get(f"/api/runs/{run.id}/transcript", params={"item": 1, "compactions": 0}).status_code) == (0, 200)
    r = client.get(f"/api/runs/{run.id}/transcript", params={"item": 1, "compactions": 3})
    assert r.status_code == 409 and r.json()["error"] == "the context changed"


def test_transcript_without_a_session_or_a_readable_file(env, monkeypatch):
    client, db, cfg = env
    run = make(db, prompt="x")
    runs.update_run(db, run.id, status="queued", backend="claude")
    assert client.get(f"/api/runs/{run.id}/transcript").json() == {"available": False, "reason": "This conversation has no agent session yet."}
    runs.update_run(db, run.id, session_id="sess2")
    folder = cfg.claude_projects / "f"
    folder.mkdir(parents=True)
    (folder / "sess2.jsonl").mkdir()  # not a file: nothing found
    assert "no longer" in client.get(f"/api/runs/{run.id}/transcript").json()["reason"]
    (folder / "sess2.jsonl").rmdir()
    (folder / "sess2.jsonl").write_text("{}")
    from nova import transcript

    def broken(path):
        raise OSError("gone")
    monkeypatch.setattr(transcript, "read_items", broken)
    r = client.get(f"/api/runs/{run.id}/transcript")
    assert r.status_code == 200 and "no longer" in r.json()["reason"]


def test_a_working_run_borrows_the_window_an_earlier_run_on_its_model_reported(env):
    client, db, _ = env
    old, other, now = make(db, prompt="a"), make(db, prompt="b"), make(db, prompt="c")
    runs.update_run(db, old.id, status="finished", backend="claude", model="m")
    runs.append_event(db, old.id, "usage", {"limit": 1000})
    runs.update_run(db, other.id, status="finished", backend="claude", model="bigger")
    runs.append_event(db, other.id, "usage", {"limit": 9000})
    runs.update_run(db, now.id, status="running", backend="claude", model="m")
    body = client.get(f"/api/runs/{now.id}/context").json()
    assert (body["used"], body["limit"], body["limit_earlier"]) == (None, None, False)  # nothing to show a share of
    runs.append_event(db, now.id, "usage", {"input": 100, "cache_read": 0, "cache_write": 0, "output": 1})
    body = client.get(f"/api/runs/{now.id}/context").json()
    assert (body["used"], body["limit"], body["limit_earlier"]) == (100, 1000, True)
    runs.append_event(db, now.id, "usage", {"limit": 2000})
    body = client.get(f"/api/runs/{now.id}/context").json()
    assert (body["limit"], body["limit_earlier"]) == (2000, False)
    assert runs.known_window(db, "claude", "unseen") is None and runs.known_window(db, "claude", "bigger") == 9000


# -- going back to an earlier message -------------------------------------------

ANSWER = "11111111-2222-4333-8444-555555555555"


def write_session(cfg, session, rows):
    folder = cfg.claude_projects / "-work"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{session}.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")


def two_answers(db, cfg, session="abc-1", file=True, backend="claude"):
    """first and second, both answered in one session; the file has an answer at each run's end."""
    first = make(db, prompt="first", backend_choice="claude")
    runs.update_run(db, first.id, status="finished", backend=backend, session_id=session,
                    finished_at="2026-12-21T10:00:05.000000Z")
    second = make(db, prompt="second", backend_choice="claude", session_id=session, parent_run_id=first.id, follow_up=True)
    runs.update_run(db, second.id, status="finished", backend=backend, session_id=session,
                    finished_at="2026-12-21T10:01:05.000000Z")
    if file:
        write_session(cfg, session, [
            {"type": "assistant", "uuid": ANSWER, "timestamp": "2026-12-21T10:00:04.900Z", "message": {}},
            {"type": "assistant", "uuid": "22222222-2222-4333-8444-555555555555", "timestamp": "2026-12-21T10:01:04.900Z", "message": {}}])
    return first, second


def test_a_reply_to_an_earlier_run_goes_back_to_its_answer(env):
    client, db, cfg = env
    alive(db)
    first, second = two_answers(db, cfg)
    r = post(client, f"/api/runs/{first.id}/reply", {"text": "another way", "back": True})
    assert r.status_code == 201, r.text
    back = runs.get_run(db, r.json()["id"])
    assert (back.parent_run_id, back.session_id, back.resume_at, back.follow_up) == (first.id, "abc-1", ANSWER, 1)
    assert [r.id for r in runs.thread(db, first.id)] == [first.id, second.id, back.id]


def test_going_back_is_refused_with_a_reason_and_queues_nothing(env):
    client, db, cfg = env
    alive(db)
    first, second = two_answers(db, cfg)
    before = len(runs.list_runs(db))
    runs.update_run(db, second.id, status="running")
    r = post(client, f"/api/runs/{first.id}/reply", {"text": "x", "back": True})
    assert r.status_code == 409 and r.json()["error"] == "Wait for the conversation to finish, or stop it first."
    assert runs.get_run(db, second.id).status == "running"  # not stopped
    runs.update_run(db, second.id, status="finished")
    runs.update_run(db, first.id, backend="opencode")
    r = post(client, f"/api/runs/{first.id}/reply", {"text": "x", "back": True})
    assert r.status_code == 409 and "Only a Claude conversation can go back" in r.json()["error"]
    runs.update_run(db, first.id, backend="claude", session_id="ses_1")
    assert "Only a Claude conversation can go back" in post(client, f"/api/runs/{first.id}/reply", {"text": "x", "back": True}).json()["error"]
    assert len(runs.list_runs(db)) == before


def test_going_back_needs_the_agents_record_of_that_message(env):
    client, db, cfg = env
    alive(db)
    gone, _ = two_answers(db, cfg, file=False)
    early, _ = two_answers(db, cfg, session="abc-2", file=False)
    write_session(cfg, "abc-2", [{"type": "assistant", "uuid": ANSWER, "timestamp": "2026-12-21T11:00:00.000Z", "message": {}}])
    for run in (gone, early):
        r = post(client, f"/api/runs/{run.id}/reply", {"text": "x", "back": True})
        assert r.status_code == 409 and "no longer on this machine" in r.json()["error"]


def test_going_back_on_another_agent_hands_over_as_text(env):
    client, db, cfg = env
    alive(db)
    first, _ = two_answers(db, cfg, file=False, backend="opencode")  # no file needed: the session is not resumed
    runs.update_run(db, first.id, session_id="ses_1")
    r = post(client, f"/api/runs/{first.id}/reply", {"text": "x", "backend": "claude", "back": True})
    assert r.status_code == 201, r.text
    back = runs.get_run(db, r.json()["id"])
    assert back.session_id is None and back.resume_at is None and back.parent_run_id == first.id


def test_the_thread_marks_the_runs_the_agent_no_longer_remembers(env):
    client, db, cfg = env
    first, second = two_answers(db, cfg)
    third = make(db, prompt="third", parent_run_id=first.id, follow_up=True, resume_at=ANSWER)
    fourth = make(db, prompt="fourth", parent_run_id=third.id, follow_up=True)
    fifth = make(db, prompt="fifth", parent_run_id=first.id, follow_up=True, resume_at=ANSWER)  # back a second time
    body = client.get(f"/api/runs/sessions/{fourth.id}").json()
    assert {r["id"]: r["reverted"] for r in body["runs"]} == {
        first.id: False, second.id: True, third.id: True, fourth.id: True, fifth.id: False}
    assert body["runs"][-1]["resume_at"] == ANSWER


def test_a_conversation_that_never_went_back_has_nothing_reverted(env):
    client, db, cfg = env
    first, second = two_answers(db, cfg)
    restart = make(db, prompt="first", parent_run_id=second.id)  # a restart links the same way, without follow_up
    body = client.get(f"/api/runs/sessions/{first.id}").json()
    assert [r["reverted"] for r in body["runs"]] == [False, False, False] and body["runs"][-1]["id"] == restart.id


def test_a_reply_to_an_earlier_message_without_back_joins_the_end_of_the_conversation(env):
    client, db, cfg = env
    alive(db)
    first, second = two_answers(db, cfg)
    r = post(client, f"/api/runs/{first.id}/reply", {"text": "from a page that is behind"})
    assert r.status_code == 201, r.text
    joined = runs.get_run(db, r.json()["id"])
    assert (joined.parent_run_id, joined.session_id, joined.resume_at) == (second.id, "abc-1", None)
    assert [r["reverted"] for r in client.get(f"/api/runs/sessions/{first.id}").json()["runs"]] == [False] * 3


def test_a_reply_to_an_earlier_message_without_back_follows_the_rules_of_the_newest_run(env):
    client, db, cfg = env
    alive(db)
    first, second = two_answers(db, cfg)
    runs.update_run(db, second.id, status="running")
    stopped = post(client, f"/api/runs/{first.id}/reply", {"text": "x"})  # a running run with a session: stopped, as a normal reply does
    assert stopped.status_code == 201 and runs.get_run(db, second.id).status == "cancelling"


def test_back_must_be_a_boolean_and_means_nothing_on_the_newest_run(env):
    client, db, cfg = env
    alive(db)
    first, second = two_answers(db, cfg)
    for bad in ("yes", 1, None):
        r = post(client, f"/api/runs/{first.id}/reply", {"text": "x", "back": bad})
        assert r.status_code == 400 and r.json()["error"] == "back must be true or false"
    same = post(client, f"/api/runs/{second.id}/reply", {"text": "x", "back": True})
    assert same.status_code == 201 and runs.get_run(db, same.json()["id"]).resume_at is None


def failed_back(db, cfg, status="error"):
    """first and second answered, third went back to first and ended before the CLI reported its new session."""
    first, second = two_answers(db, cfg)
    third = make(db, prompt="third", backend_choice="claude", session_id="abc-1", parent_run_id=first.id,
                 follow_up=True, resume_at=ANSWER)
    runs.update_run(db, third.id, status=status, backend="claude", session_id="abc-1", error="usage limit")
    return third


@pytest.mark.parametrize("route,body", [("resume", {}), ("reply", {"text": "go on"})])
def test_continuing_a_go_back_that_failed_before_its_fork_still_goes_back(env, route, body):
    client, db, cfg = env
    alive(db)
    third = failed_back(db, cfg, "error" if route == "resume" else "cancelled")  # a reply to a stopped run is fine too
    again = runs.get_run(db, post(client, f"/api/runs/{third.id}/{route}", body).json()["id"])
    assert (again.session_id, again.resume_at, again.parent_run_id) == ("abc-1", ANSWER, third.id)


@pytest.mark.parametrize("route,body", [("resume", {}), ("reply", {"text": "go on"})])
def test_continuing_a_go_back_whose_fork_happened_does_not_go_back_again(env, route, body):
    client, db, cfg = env
    alive(db)
    third = failed_back(db, cfg)
    runs.update_run(db, third.id, session_id="abc-new")
    again = runs.get_run(db, post(client, f"/api/runs/{third.id}/{route}", body).json()["id"])
    assert (again.session_id, again.resume_at) == ("abc-new", None)


def test_going_back_to_a_go_back_that_failed_before_its_fork_uses_its_own_point(env):
    client, db, cfg = env
    alive(db)
    first, second = two_answers(db, cfg)
    third = make(db, prompt="third", backend_choice="claude", session_id="abc-1", parent_run_id=first.id,
                 follow_up=True, resume_at=ANSWER)  # went back to first, died before its session existed
    runs.update_run(db, third.id, status="error", backend="claude", session_id="abc-1",
                    finished_at="2026-12-21T10:02:05.000000Z")
    write_session(cfg, "abc-1", [
        {"type": "assistant", "uuid": ANSWER, "timestamp": "2026-12-21T10:00:04.900Z", "message": {}},
        {"type": "assistant", "uuid": "22222222-2222-4333-8444-555555555555", "timestamp": "2026-12-21T10:01:04.900Z", "message": {}}])
    fourth = make(db, prompt="fourth", backend_choice="claude", session_id="abc-1", parent_run_id=third.id, follow_up=True)
    runs.update_run(db, fourth.id, status="finished", backend="claude", session_id="abc-2", finished_at="2026-12-21T10:03:00.000000Z")
    r = post(client, f"/api/runs/{third.id}/reply", {"text": "x", "back": True})  # back to before fourth, i.e. after third
    assert r.status_code == 201, r.text
    assert runs.get_run(db, r.json()["id"]).resume_at == ANSWER  # not the second's answer, which third never kept


def test_resume_restart_and_compact_refuse_a_run_that_has_newer_messages(env):
    client, db, cfg = env
    alive(db)
    first, second = two_answers(db, cfg)
    runs.update_run(db, first.id, status="error", error="boom")
    before = len(runs.list_runs(db))
    for action in ("resume", "restart", "compact"):
        r = post(client, f"/api/runs/{first.id}/{action}")
        assert r.status_code == 409 and r.json()["error"] == "This conversation has newer messages: open it again and use its last message.", action
    assert len(runs.list_runs(db)) == before


def test_going_back_to_right_after_a_compact_is_refused(env):
    client, db, cfg = env
    alive(db)
    first, second = two_answers(db, cfg)
    compact = make(db, prompt="/compact", backend_choice="claude", session_id="abc-1", parent_run_id=second.id, follow_up=True)
    runs.update_run(db, compact.id, status="finished", backend="claude", session_id="abc-1", finished_at="2026-12-21T10:02:05.000000Z")
    last = make(db, prompt="more", backend_choice="claude", session_id="abc-1", parent_run_id=compact.id, follow_up=True)
    runs.update_run(db, last.id, status="finished", backend="claude", session_id="abc-1")
    r = post(client, f"/api/runs/{compact.id}/reply", {"text": "x", "back": True})
    assert r.status_code == 409 and r.json()["error"] == "Go back to before the Compact message instead."
    assert post(client, f"/api/runs/{second.id}/reply", {"text": "x", "back": True}).status_code == 201  # before the compact itself
