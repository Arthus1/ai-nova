import re
import threading
import time

import pytest

from nova import runs
from nova.store import open_db


@pytest.fixture
def db(tmp_path):
    return open_db(tmp_path / "nova.db")


def test_create_and_get(db):
    run = runs.create_run(db, prompt="say ready", skill="health-check", mode="ask",
                          backend_choice="claude", model_choice="haiku", conversation_id="c1")
    got = runs.get_run(db, run.id)
    assert got == run
    assert (got.status, got.mode, got.skill, got.backend_choice) == ("queued", "ask", "health-check", "claude")
    assert got.queued_at and got.started_at is None
    assert runs.get_run(db, "r-000000") is None


def test_id_format(db):
    ids = {runs.create_run(db, prompt="x").id for _ in range(30)}
    assert len(ids) == 30 and all(re.fullmatch(r"r-[0-9a-f]{6}", i) for i in ids)


def test_claim_is_oldest_first_and_once(db):
    a = runs.create_run(db, prompt="a")
    b = runs.create_run(db, prompt="b")
    first = runs.claim_next(db, 111)
    second = runs.claim_next(db, 111)
    assert (first.id, second.id) == (a.id, b.id)
    assert first.status == "running" and first.runner_pid == 111 and first.started_at
    assert runs.claim_next(db, 111) is None


def test_claim_is_atomic_across_connections(tmp_path):
    path = tmp_path / "nova.db"
    setup = open_db(path)
    for i in range(20):
        runs.create_run(setup, prompt=str(i))
    claimed, errors = [], []

    def worker():
        con = open_db(path)
        try:
            while (run := runs.claim_next(con, 1)) is not None:
                claimed.append(run.id)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and len(claimed) == 20 and len(set(claimed)) == 20


def test_list_order(db):
    done = runs.create_run(db, prompt="done")
    runs.update_run(db, done.id, status="finished")
    queued = runs.create_run(db, prompt="queued")
    running = runs.create_run(db, prompt="running")
    runs.update_run(db, running.id, status="running")
    newest = runs.create_run(db, prompt="newest")
    runs.update_run(db, newest.id, status="error")
    order = [r.id for r in runs.list_runs(db)]
    assert order[:2] == [running.id, queued.id]
    assert order[2:] == [newest.id, done.id]


def test_update_rejects_unknown_fields(db):
    run = runs.create_run(db, prompt="x")
    with pytest.raises(ValueError):
        runs.update_run(db, run.id, nope=1)


def test_events_seq_and_after(db):
    run = runs.create_run(db, prompt="x")
    assert runs.append_event(db, run.id, "tool_start", {"id": "t1", "tool": "Bash", "arg": "ls"}) == 1
    assert runs.append_event(db, run.id, "text", {"text": "hi"}) == 2
    other = runs.create_run(db, prompt="y")
    assert runs.append_event(db, other.id, "text", {"text": "x"}) == 1
    events = runs.events_after(db, run.id, 0)
    assert [(e["seq"], e["kind"]) for e in events] == [(1, "tool_start"), (2, "text")]
    assert events[0]["data"]["tool"] == "Bash" and events[0]["at"]
    assert [e["seq"] for e in runs.events_after(db, run.id, 1)] == [2]


def test_heartbeat_age(db):
    assert runs.read_heartbeat(db) is None
    runs.write_heartbeat(db, 42, 1, {"backends": {"claude": True}})
    beat = runs.read_heartbeat(db)
    assert (beat["pid"], beat["slots_in_use"], beat["info"]["backends"]["claude"]) == (42, 1, True)
    assert 0 <= beat["age_s"] < 2
    time.sleep(0.01)
    runs.write_heartbeat(db, 43, 0, {})
    assert runs.read_heartbeat(db)["pid"] == 43


# -- finding a past session ---------------------------------------------------------

def _session(db):
    """A run, its reply and a resume of the reply: one session of three runs."""
    first = runs.create_run(db, prompt="fix the flaky login test")
    runs.update_run(db, first.id, status="finished", session_id="ses_a", output="The test waited 2 s.")
    reply = runs.create_run(db, prompt="now make it 5 s", parent_run_id=first.id, session_id="ses_a")
    runs.update_run(db, reply.id, status="error", session_id="ses_a", error="usage limit")
    resume = runs.create_run(db, prompt="continue", parent_run_id=reply.id, session_id="ses_a")
    runs.update_run(db, resume.id, status="finished", session_id="ses_a")
    runs.append_event(db, resume.id, "text", {"text": "Zmieniłem timeout w conftest.py na 5 sekund."})
    return first, resume


def test_sessions_group_a_run_with_its_replies_newest_first(db):
    first, resume = _session(db)
    other = runs.create_run(db, prompt="write the weekly report")
    found = runs.search_sessions(db)
    assert [s["session"] for s in found] == [other.id, first.id]
    session = found[1]
    assert (session["title"], session["runs"], session["latest"].id) == ("fix the flaky login test", 3, resume.id)
    assert session["snippet"] is None


def test_search_finds_prompts_answers_errors_and_agent_text(db):
    first, resume = _session(db)
    runs.create_run(db, prompt="write the weekly report")
    for query in ("FLAKY", "waited 2", "usage limit", "conftest", "Zmieniłem", "ZMIENIŁEM"):
        found = runs.search_sessions(db, query)
        assert [s["session"] for s in found] == [first.id], query
        assert found[0]["latest"].id == resume.id and query.lower() in found[0]["snippet"].lower()
    assert runs.search_sessions(db, "nothing like this") == []


def test_search_treats_wildcards_as_text(db):
    runs.create_run(db, prompt="rename a_b to c")
    runs.create_run(db, prompt="rename axb to c")
    assert [s["title"] for s in runs.search_sessions(db, "a_b")] == ["rename a_b to c"]
    assert runs.search_sessions(db, "100%") == []


def test_snippet_is_cut_around_the_match():
    text = "x" * 200 + " the needle here " + "y" * 200
    got = runs._snippet(text, "NEEDLE")
    assert got.startswith("…") and got.endswith("…") and "the needle here" in got and len(got) < 160


def test_search_survives_a_parent_loop_and_respects_the_limit(db):
    a = runs.create_run(db, prompt="a")
    b = runs.create_run(db, prompt="b", parent_run_id=a.id)
    runs.update_run(db, a.id, parent_run_id=b.id)  # never happens, must not hang
    for n in range(5):
        runs.create_run(db, prompt=f"other {n}")
    assert len(runs.search_sessions(db, limit=3)) == 3
