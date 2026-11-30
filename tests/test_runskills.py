"""Skills for a run: short summaries for the picker, several skills per run, the agent's instructions."""
from types import SimpleNamespace

import pytest

from nova import runs, runskills
from nova.backends import build_prompt
from nova.jev import task_text

from test_api_runs import alive, env, post  # noqa: F401


@pytest.mark.parametrize("description,summary", [
    ("Persistent AI knowledge base (LLM Wiki). Use to ingest sources, query cross-session memory, or lint "
     "the knowledge base. Triggered at repo start, on errors.",
     "Persistent AI knowledge base (LLM Wiki)."),
    ('MUST run for full maintenance pass: "run dream", "dream", "consolidate memory", "maintenance '
     'pass", "tidy up the OS". Combines brain LINT + skills health-check + inventory drift detection into a single '
     'consolidated run. For individual audits, use health-check or brain directly. - run dream, dream, maintenance',
     "Combines brain LINT + skills health-check + inventory drift detection into a single consolidated run."),
    ('Run a WCAG 2.1 AA accessibility audit on a design or page. Trigger with "audit accessibility", "check a11y".',
     "Run a WCAG 2.1 AA accessibility audit on a design or page."),
    ("Use when facing 2+ independent tasks that can be worked on without shared state",
     "Use when facing 2+ independent tasks that can be worked on without shared state"),
    ("", ""),
])
def test_summary(description, summary):
    assert runskills.summary(description) == summary


def test_a_long_summary_is_cut_at_a_word():
    text = runskills.summary("Word " * 60)
    assert len(text) <= 121 and text.endswith("…") and not text.endswith(" …")


def test_skill_list_round_trip():
    assert runskills.join(["brain", "design:design-critique"]) == "brain,design:design-critique"
    assert runskills.split("brain,design:design-critique") == ["brain", "design:design-critique"]
    assert runskills.split(None) == [] and runskills.split("") == []


def test_the_prompt_names_every_skill_in_order():
    one = SimpleNamespace(prompt="tidy up", skill="brain", attachment_list=lambda: [])
    assert build_prompt(one).startswith("Use the `brain` skill.\n\ntidy up")
    one.skill = "brain,dream"
    assert build_prompt(one).startswith("Use these skills, in this order: `brain`, then `dream`.\n\ntidy up")
    assert task_text(one).startswith("Use the brain, dream skills.")


def test_the_picker_list(env):
    client, db, cfg = env
    found = client.get("/api/runs/skills").json()
    graft = next(s for s in found if s["id"] == "graft")
    assert graft["summary"] == "Live code navigation with the graft CLI." and graft["source"] == "user"
    assert all(set(s) == {"id", "name", "summary", "source", "status"} for s in found)


def test_a_run_with_several_skills(env):
    client, db, _ = env
    alive(db)
    r = post(client, "/api/runs", {"prompt": "go", "skills": ["graft", "plain"]})
    assert r.status_code == 201 and r.json()["skill"] == "graft,plain"
    assert runs.get_run(db, r.json()["id"]).skill == "graft,plain"
    assert post(client, "/api/runs", {"prompt": "go", "skills": ["graft", "nope"]}).status_code == 400
    assert post(client, "/api/runs", {"prompt": "go", "skills": ["graft"] * 2}).json()["skill"] == "graft"
    assert post(client, "/api/runs", {"prompt": "go", "skills": [f"s{i}" for i in range(9)]}).status_code == 400
    assert post(client, "/api/runs", {"prompt": "go", "skills": "graft"}).status_code == 400
    # the one-skill form still works
    assert post(client, "/api/runs", {"prompt": "go", "skill": "graft"}).json()["skill"] == "graft"
