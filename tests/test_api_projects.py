"""Projects and changes over HTTP. Real git in tmp_path."""

from pathlib import Path

import pytest

from nova import projects, runs

from test_api_runs import alive, env, post  # noqa: F401  (env is a fixture)
from test_projects import commit_in, repo


@pytest.fixture
def two(tmp_path):
    return repo(tmp_path, "cli"), repo(tmp_path, "api")


def make_project(client, cli, api):
    r = post(client, "/api/projects", {"name": "Telemetry", "notes": "CLI posts to API",
                                       "repos": [{"path": cli, "role": "CLI"}, {"path": api, "role": "API"}]})
    assert r.status_code == 201, r.text
    return r.json()


def test_projects_crud(env, two, tmp_path):
    client, db, _ = env
    cli, api = two
    made = make_project(client, cli, api)
    assert made["id"] == "telemetry" and [r["name"] for r in made["repos"]] == ["cli", "api"]
    assert [p["id"] for p in client.get("/api/projects").json()] == ["telemetry"]
    changed = client.put("/api/projects/telemetry", json={**made, "name": "Telemetry stack"})
    assert changed.status_code == 200 and changed.json()["name"] == "Telemetry stack"
    plain = tmp_path / "plain"
    plain.mkdir()
    bad = post(client, "/api/projects", {"name": "X", "repos": [{"path": str(plain)}]})
    assert bad.status_code == 400 and "not a git repo" in bad.json()["error"]
    assert client.delete("/api/projects/telemetry").status_code == 204
    assert client.get("/api/projects").json() == []
    assert client.put("/api/projects/nope", json=made).status_code == 404


def test_project_run_opens_a_change(env, two, cfg):
    client, db, _ = env
    alive(db)
    make_project(client, *two)
    r = post(client, "/api/runs", {"prompt": "Rename the field", "project_id": "telemetry"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["change_id"] == body["id"]
    change = projects.get_change(db, body["id"])
    assert body["workspace"] == str(change.folder) and change.state == "open" and change.in_place is False
    ask = post(client, "/api/runs", {"prompt": "Where is the payload built?", "project_id": "telemetry", "mode": "ask"})
    assert projects.get_change(db, ask.json()["id"]).in_place is True
    here = post(client, "/api/runs", {"prompt": "x", "project_id": "telemetry", "in_place": True})
    assert projects.get_change(db, here.json()["id"]).in_place is True
    assert post(client, "/api/runs", {"prompt": "x", "project_id": "nope"}).status_code == 400
    both = post(client, "/api/runs", {"prompt": "x", "project_id": "telemetry", "workspace": str(cfg.data_dir)})
    assert both.status_code == 400 and "not both" in both.json()["error"]


def test_reply_keeps_the_change(env, two):
    client, db, _ = env
    alive(db)
    make_project(client, *two)
    first = post(client, "/api/runs", {"prompt": "x", "project_id": "telemetry"}).json()
    runs.update_run(db, first["id"], status="finished", session_id="s1", backend="claude")
    reply = post(client, f"/api/runs/{first['id']}/reply", {"text": "and the docs"})
    assert reply.status_code == 201, reply.text
    assert reply.json()["change_id"] == first["id"] and reply.json()["workspace"] == first["workspace"]
    assert db.execute("SELECT count(*) FROM changes").fetchone()[0] == 1


@pytest.mark.parametrize("closing,status", [("merge", "finished"), ("discard", "finished"), ("discard", "error")])
def test_reply_after_the_change_closed_opens_a_fresh_one(env, two, closing, status):
    client, db, _ = env
    alive(db)
    make_project(client, *two)
    first = post(client, "/api/runs", {"prompt": "x", "project_id": "telemetry", "in_place": closing == "discard"}).json()
    runs.update_run(db, first["id"], status=status, session_id="s1", backend="claude")
    projects.prepare(db, projects.get_change(db, first["id"]), projects.get_project(db, "telemetry"))
    assert post(client, f"/api/changes/{first['id']}/{closing}").status_code == 200
    old = projects.get_change(db, first["id"])
    assert old.state != "open"
    route = "resume" if status == "error" else "reply"
    again = post(client, f"/api/runs/{first['id']}/{route}", {"text": "and the docs"}).json()
    assert again["change_id"] == again["id"] != first["id"]
    assert again["workspace"] == str(projects.get_change(db, again["id"]).folder) != first["workspace"]
    new = projects.get_change(db, again["id"])
    assert new.state == "open" and new.in_place is old.in_place
    run = runs.get_run(db, again["id"])
    assert run.session_id is None and run.follow_up and run.parent_run_id == first["id"]
    after = projects.get_change(db, first["id"])
    assert after.state == old.state and after.repos == old.repos


def test_reply_with_skills_after_the_change_closed_keeps_the_skill(env, two):
    client, db, _ = env
    alive(db)
    make_project(client, *two)
    first = post(client, "/api/runs", {"prompt": "x", "project_id": "telemetry"}).json()
    runs.update_run(db, first["id"], status="finished", session_id="s1", backend="claude")
    assert post(client, f"/api/changes/{first['id']}/discard").status_code == 200
    again = post(client, f"/api/runs/{first['id']}/reply", {"text": "go", "skills": ["graft"]}).json()
    assert again["change_id"] != first["id"] and again["skill"] == "graft"


def test_compact_is_refused_once_the_change_is_closed(env, two):
    client, db, _ = env
    alive(db)
    make_project(client, *two)
    first = post(client, "/api/runs", {"prompt": "x", "project_id": "telemetry"}).json()
    runs.update_run(db, first["id"], status="finished", session_id="s1", backend="claude")
    assert post(client, f"/api/changes/{first['id']}/discard").status_code == 200
    before = len(runs.list_runs(db))
    r = post(client, f"/api/runs/{first['id']}/compact")
    assert r.status_code == 409 and "already discarded" in r.json()["error"]
    assert "nothing to compact" in r.json()["error"]
    assert len(runs.list_runs(db)) == before


def test_context_says_when_the_next_message_starts_a_fresh_session(env, two):
    client, db, _ = env
    alive(db)
    make_project(client, *two)
    plain = post(client, "/api/runs", {"prompt": "x"}).json()
    assert client.get(f"/api/runs/{plain['id']}/context").json()["fresh_next"] is False
    first = post(client, "/api/runs", {"prompt": "x", "project_id": "telemetry"}).json()
    runs.update_run(db, first["id"], status="finished", session_id="s1", backend="claude")
    assert client.get(f"/api/runs/{first['id']}/context").json()["fresh_next"] is False
    assert post(client, f"/api/changes/{first['id']}/discard").status_code == 200
    assert client.get(f"/api/runs/{first['id']}/context").json()["fresh_next"] is True
    again = post(client, f"/api/runs/{first['id']}/reply", {"text": "and the docs"}).json()
    assert client.get(f"/api/runs/{again['id']}/context").json()["fresh_next"] is False


def test_leaving_plan_only_in_a_project_opens_a_change_with_branches(env, two):
    client, db, _ = env
    alive(db)
    make_project(client, *two)
    first = post(client, "/api/runs", {"prompt": "x", "project_id": "telemetry", "mode": "ask"}).json()
    runs.update_run(db, first["id"], status="finished", session_id="s1", backend="claude")
    assert projects.get_change(db, first["id"]).in_place is True
    kept = post(client, f"/api/runs/{first['id']}/reply", {"text": "more"}).json()
    assert kept["change_id"] == first["id"] and kept["mode"] == "ask"
    db.execute("DELETE FROM runs WHERE id = ?", (kept["id"],))  # the first run is the newest again
    db.commit()
    work = post(client, f"/api/runs/{first['id']}/reply", {"text": "do it", "mode": "agent"}).json()
    assert work["change_id"] == work["id"] != first["id"] and work["mode"] == "agent"
    assert projects.get_change(db, work["id"]).in_place is False
    run = runs.get_run(db, work["id"])
    assert run.session_id is None and run.follow_up and run.parent_run_id == first["id"]
    assert projects.get_change(db, first["id"]).state == "open"


def test_restart_opens_a_new_change(env, two):
    client, db, _ = env
    alive(db)
    make_project(client, *two)
    first = post(client, "/api/runs", {"prompt": "x", "project_id": "telemetry", "in_place": True}).json()
    runs.update_run(db, first["id"], status="error")
    again = post(client, f"/api/runs/{first['id']}/restart").json()
    assert again["change_id"] == again["id"] != first["id"]
    assert projects.get_change(db, again["id"]).in_place is True
    assert db.execute("SELECT count(*) FROM changes").fetchone()[0] == 2


def test_change_routes(env, two):
    client, db, _ = env
    alive(db)
    cli, _ = two
    make_project(client, *two)
    run = post(client, "/api/runs", {"prompt": "x", "project_id": "telemetry"}).json()
    runs.update_run(db, run["id"], status="finished")
    change = projects.get_change(db, run["id"])
    projects.prepare(db, change, projects.get_project(db, "telemetry"))
    commit_in(change.folder / "cli", "new.txt", "hello\n")
    status = client.get(f"/api/changes/{run['id']}").json()
    assert {r["name"]: r["ahead"] for r in status["repos"]} == {"cli": 1, "api": 0}
    d = client.get(f"/api/changes/{run['id']}/diff", params={"repo": "cli"}).json()
    assert "+hello" in d["text"] and d["cut"] is False
    assert client.get(f"/api/changes/{run['id']}/diff", params={"repo": "cli", "run": run["id"]}).status_code == 404
    change = projects.get_change(db, run["id"])
    start = {"cli": change.repos["cli"]["start"]}
    projects.record_turn(db, change, projects.get_project(db, "telemetry"), run["id"], start)
    assert client.get(f"/api/changes/{run['id']}").json()["repos"][0]["turns"][run["id"]][0]["path"] == "new.txt"
    d = client.get(f"/api/changes/{run['id']}/diff", params={"repo": "cli", "run": run["id"]}).json()
    assert "+hello" in d["text"]
    merged = post(client, f"/api/changes/{run['id']}/merge", {"anyway": False})
    assert merged.status_code == 200 and merged.json() == {"merged": ["cli"]}
    assert (Path(cli) / "new.txt").is_file()
    assert client.get(f"/api/changes/{run['id']}").json()["state"] == "merged"


def test_outcome_of_a_project_run(env, two):
    client, db, _ = env
    alive(db)
    make_project(client, *two)
    run = post(client, "/api/runs", {"prompt": "x", "project_id": "telemetry"}).json()
    runs.update_run(db, run["id"], status="finished")
    change = projects.get_change(db, run["id"])
    projects.prepare(db, change, projects.get_project(db, "telemetry"))
    commit_in(change.folder / "cli", "new.txt", "hello\n")
    commit_in(change.folder / "api", "b.txt", "b\n")
    body = client.get(f"/api/runs/{run['id']}/outcome").json()
    assert body["change"] == {"id": run["id"], "state": "open", "in_place": False, "files_changed": 2}
    db.execute("DELETE FROM projects WHERE id = 'telemetry'")
    db.commit()
    assert client.get(f"/api/runs/{run['id']}/outcome").json()["change"] == {
        "id": run["id"], "state": "open", "in_place": False, "files_changed": None}


def test_outcome_of_an_in_place_run_does_not_claim_no_files(env, two):
    client, db, _ = env
    alive(db)
    make_project(client, *two)
    run = post(client, "/api/runs", {"prompt": "x", "project_id": "telemetry", "mode": "ask"}).json()
    assert client.get(f"/api/runs/{run['id']}/outcome").json()["change"] == {
        "id": run["id"], "state": "open", "in_place": True, "files_changed": None}


def test_merge_and_discard_wait_for_runs(env, two):
    client, db, _ = env
    alive(db)
    make_project(client, *two)
    run = post(client, "/api/runs", {"prompt": "x", "project_id": "telemetry"}).json()
    runs.update_run(db, run["id"], status="running")
    for action in ("merge", "discard"):
        r = post(client, f"/api/changes/{run['id']}/{action}")
        assert r.status_code == 409 and r.json()["error"] == projects.BUSY


def test_discard_route(env, two):
    client, db, _ = env
    alive(db)
    make_project(client, *two)
    run = post(client, "/api/runs", {"prompt": "x", "project_id": "telemetry"}).json()
    runs.update_run(db, run["id"], status="finished")
    projects.prepare(db, projects.get_change(db, run["id"]), projects.get_project(db, "telemetry"))
    r = post(client, f"/api/changes/{run['id']}/discard")
    assert r.status_code == 200 and r.json() == {"state": "discarded"}


def test_unknown_change_404(env):
    client, _, _ = env
    assert client.get("/api/changes/r-nope00").status_code == 404
    assert post(client, "/api/changes/r-nope00/merge").status_code == 404


def test_cleanup_discards_an_empty_change_and_keeps_one_with_work(env, two):
    """A stopped run whose change holds nothing can be deleted; its worktrees and branches go with it."""
    client, db, _ = env
    alive(db)
    make_project(client, *two)
    made = []
    for _ in range(2):
        run = post(client, "/api/runs", {"prompt": "x", "project_id": "telemetry"}).json()
        runs.update_run(db, run["id"], status="cancelled")
        projects.prepare(db, projects.get_change(db, run["id"]), projects.get_project(db, "telemetry"))
        made.append(run["id"])
    idle, busy = made
    (projects.get_change(db, busy).folder / "cli" / "new.txt").write_text("work in progress")
    dry = post(client, "/api/runs/delete", {"ids": made, "dry_run": True}).json()
    assert dry["would_delete"] == 1 and [k["id"] for k in dry["kept"]] == [busy]
    assert "work in it" in dry["kept"][0]["why"] and projects.get_change(db, idle).state == "open"
    done = post(client, "/api/runs/delete", {"ids": made}).json()
    assert done["ids"] == [idle] and runs.get_run(db, busy) is not None
    gone = projects.get_change(db, idle)
    assert gone.state == "discarded" and not gone.folder.exists()
    assert projects.get_change(db, busy).state == "open"


def test_going_back_after_the_change_was_merged_opens_a_fresh_change_without_a_session(env, two):
    client, db, _ = env
    alive(db)
    make_project(client, *two)
    first = post(client, "/api/runs", {"prompt": "x", "project_id": "telemetry"}).json()
    runs.update_run(db, first["id"], status="finished", session_id="ses_1", backend="opencode")
    projects.prepare(db, projects.get_change(db, first["id"]), projects.get_project(db, "telemetry"))
    second = runs.create_run(db, prompt="more", parent_run_id=first["id"], change_id=first["id"], follow_up=True)
    runs.update_run(db, second.id, status="finished", session_id="ses_1", backend="opencode")
    assert post(client, f"/api/changes/{first['id']}/merge", {"anyway": False}).status_code == 200
    again = post(client, f"/api/runs/{first['id']}/reply", {"text": "another way", "back": True})
    assert again.status_code == 201, again.text
    run = runs.get_run(db, again.json()["id"])
    assert run.session_id is None and run.resume_at is None and run.parent_run_id == first["id"]
    assert run.change_id == run.id != first["id"]
