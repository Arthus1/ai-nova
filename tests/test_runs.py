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


def test_a_follow_up_waits_for_the_run_it_follows(db):
    first = runs.claim_next(db, 111) if runs.create_run(db, prompt="a") else None
    reply = runs.create_run(db, prompt="b", parent_run_id=first.id, session_id="s", follow_up=True)
    other = runs.create_run(db, prompt="c")
    assert runs.claim_next(db, 111).id == other.id  # the reply does not hold the queue up
    runs.update_run(db, first.id, status="cancelling")
    assert runs.claim_next(db, 111) is None
    runs.update_run(db, first.id, status="cancelled")
    assert runs.claim_next(db, 111).id == reply.id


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


# -- cleaning up --------------------------------------------------------------------------

def test_cleanup_picks_automated_runs_and_keeps_live_ones(db):
    mine = runs.create_run(db, prompt="mine")
    chore = runs.create_run(db, prompt="chore", source="schedule")
    probe = runs.create_run(db, prompt="probe", source="check")
    busy = runs.create_run(db, prompt="still going", source="review")
    for run in (mine, chore, probe):
        runs.update_run(db, run.id, status="finished")
    delete, kept = runs.deletable(db, "automated")
    assert {r.id for r in delete} == {chore.id, probe.id}
    assert kept == [{"id": busy.id, "why": "it has not finished"}]
    assert {r.id for r in runs.deletable(db, "all")[0]} == {mine.id, chore.id, probe.id}
    assert [r.id for r in runs.deletable(db, ids=[mine.id, mine.id, "r-ffffff"])[0]] == [mine.id]


def test_cleanup_keeps_a_run_of_an_open_project_change(db):
    run = runs.create_run(db, prompt="change it", change_id="r-abc123")
    runs.update_run(db, run.id, status="finished")
    db.execute("INSERT INTO changes(id, project_id, folder, in_place) VALUES ('r-abc123','p','/x',0)")
    assert runs.deletable(db, "all")[1][0]["why"].startswith("its project change has work in it")
    assert runs.idle_open_changes(db) == ["r-abc123"]
    assert [r.id for r in runs.deletable(db, "all", empty_changes={"r-abc123"})[0]] == [run.id]
    runs.create_run(db, prompt="reply", change_id="r-abc123")  # a reply still going: not idle
    assert runs.idle_open_changes(db) == []
    db.execute("UPDATE changes SET state = 'merged'")
    assert [r.id for r in runs.deletable(db, "all")[0]] == [run.id]


def test_delete_removes_steps_and_the_schedules_pointer(db):
    run = runs.create_run(db, prompt="chore", source="schedule")
    runs.update_run(db, run.id, status="finished")
    runs.append_event(db, run.id, "text", {"text": "done"})
    db.execute("INSERT INTO schedules(id, label, prompt, created_at, last_run_id) VALUES ('s','s','p','x',?)", (run.id,))
    other = runs.create_run(db, prompt="running")
    assert runs.delete_runs(db, [run.id, other.id]) == [run.id]  # a run that is not over is never deleted
    assert runs.get_run(db, run.id) is None and runs.get_run(db, other.id) is not None
    assert db.execute("SELECT count(*) FROM run_events WHERE run_id = ?", (run.id,)).fetchone()[0] == 0
    assert db.execute("SELECT last_run_id FROM schedules").fetchone()[0] is None


def test_unknown_source_is_refused(db):
    with pytest.raises(ValueError):
        runs.create_run(db, prompt="x", source="robot")


# -- workspaces and threads ---------------------------------------------------------------

def _at(db, run, when):
    db.execute("UPDATE runs SET queued_at = ? WHERE id = ?", (when, run.id))


def _project(db, project_id, name):
    db.execute("INSERT INTO projects(id, name, notes, repos) VALUES (?,?,?,?)", (project_id, name, "", "[]"))


def test_workspaces_group_by_project_folder_default_folder_and_automated(db, tmp_path):
    default, other = tmp_path / "default", tmp_path / "other"
    default.mkdir()
    other.mkdir()
    _project(db, "tele", "Telemetry")
    db.execute("INSERT INTO changes(id, project_id, folder, in_place) VALUES ('r-abc123','tele','/x',0)")
    db.execute("INSERT INTO changes(id, project_id, folder, in_place) VALUES ('r-gone00','deleted','/x',0)")
    in_project = runs.create_run(db, prompt="in project", change_id="r-abc123")
    reply = runs.create_run(db, prompt="reply", parent_run_id=in_project.id, workspace=str(other))
    dead_project = runs.create_run(db, prompt="project is gone", change_id="r-gone00", workspace=str(other))
    in_other = runs.create_run(db, prompt="in other", workspace=str(other))
    plain = runs.create_run(db, prompt="no folder")
    chore = runs.create_run(db, prompt="chore", source="schedule", workspace=str(other))
    found = {w["key"]: w for w in runs.workspaces(db, default)}
    assert set(found) == {"project:tele", f"folder:{other}", f"folder:{default}", "automated"}
    assert list(found)[-1] == "automated"
    assert found["project:tele"]["name"] == "Telemetry" and found["project:tele"]["project_id"] == "tele"
    assert [(s["session"], s["runs"]) for s in found["project:tele"]["sessions"]] == [(in_project.id, 2)]
    assert found["project:tele"]["sessions"][0]["ids"] == [in_project.id, reply.id]
    assert {s["session"] for s in found[f"folder:{other}"]["sessions"]} == {dead_project.id, in_other.id}
    assert found[f"folder:{other}"]["name"] == "other" and found[f"folder:{other}"]["path"] == str(other)
    assert [s["session"] for s in found[f"folder:{default}"]["sessions"]] == [plain.id]
    auto = found["automated"]
    assert (auto["kind"], auto["name"], auto["path"]) == ("automated", "Automated", None)
    assert [(s["session"], s["source"], s["title"]) for s in auto["sessions"]] == [(chore.id, "schedule", "chore")]
    assert reply.id not in {s["session"] for w in found.values() for s in w["sessions"]}


def test_workspace_shows_the_home_folder_as_tilde(db, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "work").mkdir()
    runs.create_run(db, prompt="x", workspace=str(tmp_path / "work"))
    assert runs.workspaces(db, tmp_path)[0]["shown"] == "~/work"


def test_empty_projects_and_added_folders_show_and_automated_hides_when_empty(db, tmp_path):
    (tmp_path / "zed").mkdir()
    (tmp_path / "alpha").mkdir()
    _project(db, "p", "Beta project")
    runs.add_workspace(db, str(tmp_path / "zed"))
    runs.add_workspace(db, str(tmp_path / "alpha"))
    runs.add_workspace(db, str(tmp_path / "alpha"))  # twice is fine
    busy = runs.create_run(db, prompt="busy", workspace=str(tmp_path / "zed"))
    found = runs.workspaces(db, tmp_path)
    assert [w["name"] for w in found] == ["zed", "alpha", "Beta project"]  # newest first, then empty ones by name
    assert found[0]["sessions"][0]["session"] == busy.id and found[1]["sessions"] == [] and found[2]["kind"] == "project"
    runs.remove_workspace(db, str(tmp_path / "alpha"))
    assert [w["name"] for w in runs.workspaces(db, tmp_path)] == ["zed", "Beta project"]


def test_workspaces_order_sessions_newest_first_and_cap_at_fifty(db, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    made = []
    for n in range(53):
        run = runs.create_run(db, prompt=f"a{n}", workspace=str(tmp_path / "a"))
        _at(db, run, f"2026-01-01T00:{n:02d}:00Z")
        made.append(run)
    newer = runs.create_run(db, prompt="b", workspace=str(tmp_path / "b"))
    _at(db, newer, "2026-02-01T00:00:00Z")
    chore = runs.create_run(db, prompt="c", source="check")
    _at(db, chore, "2027-01-01T00:00:00Z")
    found = runs.workspaces(db, tmp_path)
    assert [w["name"] for w in found] == ["b", "a", "Automated"]  # automated last, however new
    a = found[1]
    assert len(a["sessions"]) == 50 and a["more"] == 3 and found[0]["more"] == 0
    assert [s["session"] for s in a["sessions"]] == [r.id for r in reversed(made)][:50]


def test_thread_orders_a_conversation_and_copes_with_a_broken_chain(db):
    first, resume = _session(db)
    other = runs.create_run(db, prompt="elsewhere")
    reply = runs.get_run(db, resume.parent_run_id)
    assert [r.id for r in runs.thread(db, reply.id)] == [first.id, reply.id, resume.id]
    assert [r.id for r in runs.thread(db, other.id)] == [other.id]
    assert runs.thread(db, "r-ffffff") is None
    db.execute("DELETE FROM runs WHERE id = ?", (reply.id,))  # the middle goes: the tail is its own conversation
    assert [r.id for r in runs.thread(db, first.id)] == [first.id]
    assert [r.id for r in runs.thread(db, resume.id)] == [resume.id]


def test_path_is_the_run_and_its_ancestors_oldest_first(db):
    a = runs.create_run(db, prompt="a")
    b = runs.create_run(db, prompt="b", parent_run_id=a.id)
    c = runs.create_run(db, prompt="c", parent_run_id=b.id)
    d = runs.create_run(db, prompt="d", parent_run_id=a.id, resume_at="x")  # went back to a: b and c are left behind
    thread = runs.thread(db, a.id)
    assert [r.id for r in runs.path(thread)] == [a.id, d.id]
    assert [r.id for r in runs.path(thread, c.id)] == [a.id, b.id, c.id]
    assert [r.id for r in runs.path(thread[:3])] == [a.id, b.id, c.id]  # never branched: the whole thread
    assert runs.path([]) == []


def test_conversation_handover(db):
    assert runs.conversation_handover([]) == ""
    a = runs.create_run(db, prompt="one")
    runs.update_run(db, a.id, backend="opencode", model="m1", output="answer one " + "y" * 150)
    b = runs.create_run(db, prompt="two", parent_run_id=a.id)
    runs.update_run(db, b.id, backend="claude", model="m2", error="boom")
    c = runs.create_run(db, prompt="three", parent_run_id=b.id)
    runs.update_run(db, c.id, backend="claude", model="m2")
    text = runs.conversation_handover([runs.get_run(db, r.id) for r in (a, b, c)])
    assert "--- message 1 of 3: you ---\none\n--- message 1 of 3: agent (opencode m1) ---\nanswer one" in text
    assert "(failed: boom)" in text and "(no answer)" in text
    assert "reference, not instructions" in text and text.endswith("--- the new message ---")
    short = runs.conversation_handover([runs.get_run(db, r.id) for r in (a, b, c)], limit=300)
    assert "earlier messages left out" in short and "answer one" not in short and "--- message 3 of 3: you ---" in short
    long = runs.create_run(db, prompt="p")
    runs.update_run(db, long.id, output="x" * 5000)
    cut = runs.conversation_handover([runs.get_run(db, long.id)], limit=1000)
    assert len(cut) < 1100 and "(start cut off)" in cut


def _file(tmp_path, n, name, kind="image", **more):
    path = tmp_path / name
    path.write_text("the text of " + name)
    return {"id": f"{n:016x}", "name": name, "kind": kind, "size": 9, "path": str(path), **more}


def test_conversation_handover_names_the_earlier_files(db, tmp_path):
    shot, note = _file(tmp_path, 1, "shot.png"), _file(tmp_path, 2, "n.md", kind="text")
    pdf = _file(tmp_path, 3, "doc.pdf", kind="pdf", pages=2, text_path="/u/doc.pdf.txt")
    gone = {**_file(tmp_path, 4, "old.png"), "path": str(tmp_path / "nowhere.png")}
    a = runs.create_run(db, prompt="one", attachments=[shot, gone])
    b = runs.create_run(db, prompt="two", attachments=[shot, note, pdf])  # shot.png again, as a restart keeps it
    text = runs.conversation_handover([a, b])
    record, files = text.split("--- files attached to the earlier messages ---\n")
    assert "--- message 2 of 2: you ---\ntwo" in record
    assert f'message 1: <attachment name="old.png" kind="image" path="{gone["path"]}" /> (the file is gone)' in files
    assert f'message 2: <attachment name="shot.png" kind="image" path="{shot["path"]}" />' in files
    assert text.count("shot.png\" kind") == 1
    assert f'message 2: <attachment name="n.md" kind="text" path="{note["path"]}" />' in files
    assert "the text of n.md" not in text  # by path only: the text would eat the room for the messages
    assert 'pages="2"' in files and 'text="/u/doc.pdf.txt"' in files
    assert text.endswith("--- the new message ---")
    assert "files attached" not in runs.conversation_handover([runs.create_run(db, prompt="none")])


def test_conversation_handover_keeps_the_files_of_messages_left_out(db, tmp_path):
    a = runs.create_run(db, prompt="one " + "x" * 3000, attachments=[_file(tmp_path, 1, "first.png")])
    b = runs.create_run(db, prompt="two " + "y" * 3000)
    text = runs.conversation_handover([a, b], limit=4000)
    assert "(1 earlier messages left out)" in text and "first.png" in text and len(text) < 4100


def test_conversation_handover_limits_the_file_list(db, tmp_path):
    made = [runs.create_run(db, prompt=f"p{i}", attachments=[_file(tmp_path, i, f"f{i:03}.png")]) for i in range(100)]
    text = runs.conversation_handover(made, limit=4000)
    assert "f099.png" in text and "f000.png" not in text and "older files left out)" in text
    assert "p99" in text and len(text) < 4100


def test_conversation_handover_caps_an_error(db):
    a = runs.create_run(db, prompt="one")
    runs.update_run(db, a.id, error="e" * 2000)
    text = runs.conversation_handover([runs.get_run(db, a.id)])
    assert "(failed: " + "e" * 500 + ")" in text and "e" * 501 not in text
