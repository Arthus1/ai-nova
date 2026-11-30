from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from nova import runs, schedules

from test_api_runs import alive, env, post  # noqa: F401  (env is a fixture)


@pytest.fixture
def cfg(cfg, skills):
    """The chores are seeded only for installed skills: install the four, and a local agent."""
    for name in ("memory-observe", "health-check", "skill-lifecycle", "dream"):
        (skills / name).mkdir(exist_ok=True)
        (skills / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n")
    return replace(cfg, runs_local_agent="local-agent.py")


def test_list_shows_the_chores(env):
    client, db, cfg = env
    body = client.get("/api/schedules").json()
    chores = {s["label"]: s for s in body["schedules"] if s["source"] == "chore"}
    assert set(chores) == {"memory-observe", "health-check", "skill-lifecycle", "dream"}
    assert chores["dream"]["cron"] == "0 11 1 * *" and chores["dream"]["next_run_at"]
    assert chores["dream"]["last_status"] is None


def test_add_a_cron_schedule(env):
    client, db, _ = env
    r = post(client, "/api/schedules", {"skill": "graft", "cron": "15 8 * * 1-5", "model": "opencode/x"})
    assert r.status_code == 201
    s = r.json()
    assert (s["label"], s["prompt"], s["source"], s["model"]) == (
        "graft", "Run scheduled routine: graft", "custom", "opencode/x")
    assert datetime.fromisoformat(s["next_run_at"]).minute == 15


def test_add_a_one_off(env):
    client, db, _ = env
    when = (datetime.now() + timedelta(days=1)).replace(second=0, microsecond=0)
    r = post(client, "/api/schedules", {"prompt": "water the plants", "run_at": when.strftime("%Y-%m-%dT%H:%M")})
    assert r.status_code == 201
    s = r.json()
    assert s["label"] == "water the plants" and s["cron"] is None
    assert datetime.fromisoformat(s["next_run_at"]).replace(tzinfo=None) == when


@pytest.mark.parametrize("body,needle", [
    ({"skill": "graft", "cron": "61 * * * *"}, "cron"),
    ({"skill": "graft", "cron": "every day"}, "five fields"),
    ({"skill": "graft"}, "either"),
    ({"skill": "graft", "cron": "0 9 * * *", "run_at": "2030-01-01T09:00"}, "either"),
    ({"prompt": "x", "run_at": "2001-01-01T09:00"}, "past"),
    ({"prompt": "x", "run_at": "soon"}, "date"),
    ({"skill": "no-such-skill", "cron": "0 9 * * *"}, "no skill"),
    ({"cron": "0 9 * * *"}, "prompt or a skill"),
    ({"prompt": "x", "cron": "0 9 * * *", "model": "--help"}, "model"),
    ({"prompt": "x", "cron": "0 9 * * *", "backend": "bash"}, "backend"),
])
def test_bad_schedules_are_refused_with_the_reason(env, body, needle):
    client, db, _ = env
    r = post(client, "/api/schedules", body)
    assert r.status_code == 400 and needle in r.json()["error"]


def test_run_now_pause_resume_delete(env):
    client, db, _ = env
    sid = post(client, "/api/schedules", {"prompt": "hello", "cron": "0 9 * * *"}).json()["id"]
    assert post(client, f"/api/schedules/{sid}/run").status_code == 409  # runner down
    alive(db)
    run = post(client, f"/api/schedules/{sid}/run").json()
    assert runs.get_run(db, run["id"]).prompt == "hello"
    listed = {s["id"]: s for s in client.get("/api/schedules").json()["schedules"]}
    assert listed[sid]["last_run_id"] == run["id"] and listed[sid]["last_status"] == "queued"
    assert post(client, f"/api/schedules/{sid}/pause").json()["enabled"] == 0
    assert post(client, f"/api/schedules/{sid}/resume").json()["enabled"] == 1
    assert client.delete(f"/api/schedules/{sid}").status_code == 204
    assert schedules.get_schedule(db, sid) is None


def test_chores_are_paused_not_deleted_and_unknown_ids_are_404(env):
    client, db, _ = env
    client.get("/api/schedules")
    r = client.delete("/api/schedules/chore:dream")
    assert r.status_code == 400 and "pause" in r.json()["error"]
    assert post(client, "/api/schedules/nope/pause").status_code == 404
    assert client.delete("/api/schedules/nope").status_code == 404


