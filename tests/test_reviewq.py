import json
import os

import pytest

from nova import reviewq, runs, schedules
from nova.config import Config
from nova.store import open_db


@pytest.fixture
def setup(tmp_path):
    cfg = Config(data_dir=tmp_path / "data")
    queue = cfg.review_queue_dir
    queue.mkdir(parents=True)
    db = open_db(cfg.db_path)
    return cfg, db, queue


def signal(queue, name, **fields):
    path = queue / f"{name}.json"
    path.write_text(json.dumps({"session_id": name, "transcript_path": f"/t/{name}.jsonl",
                                "skills_used": ["graft"], **fields}))
    return path


def reviews(db):
    return [r for r in runs.list_runs(db) if r.skill == reviewq.REVIEW_SKILL]


def test_a_long_session_is_reviewed(setup):
    cfg, db, queue = setup
    path = signal(queue, "s1", tool_count=7)
    queued = reviewq.poll(db, cfg)
    [run] = reviews(db)
    assert queued == [run.id] and not path.exists() and run.source == "review"
    assert run.model_choice == "opencode/deepseek-v4.1-flash-free" and run.backend_choice == "auto"
    assert run.prompt == ("Review session s1.\nTranscript: /t/s1.jsonl\nSkills used: graft\n"
                          "Tool calls: 7\nHad errors: False")


def test_errors_count_even_in_a_short_session(setup):
    cfg, db, queue = setup
    signal(queue, "s1", tool_count=1, had_errors=True)
    assert len(reviewq.poll(db, cfg)) == 1


def test_a_short_clean_session_is_dropped(setup):
    cfg, db, queue = setup
    path = signal(queue, "s1", tool_count=4)
    assert reviewq.poll(db, cfg) == [] and not path.exists() and reviews(db) == []


def test_one_per_hour_and_the_rest_wait(setup):
    cfg, db, queue = setup
    signal(queue, "a", tool_count=9)
    signal(queue, "b", tool_count=9)
    assert len(reviewq.poll(db, cfg)) == 1
    left = list(queue.glob("*.json"))
    assert len(left) == 1  # kept for later, not lost
    assert reviewq.poll(db, cfg) == []
    # an hour later the waiting one goes
    for run in reviews(db):
        db.execute("UPDATE runs SET queued_at = '2000-01-01T00:00:00.000000Z' WHERE id = ?", (run.id,))
    db.commit()
    assert len(reviewq.poll(db, cfg)) == 1 and not list(queue.glob("*.json"))


def test_three_per_day(setup):
    cfg, db, queue = setup
    for i in range(3):
        run = runs.create_run(db, prompt="old review", skill=reviewq.REVIEW_SKILL)
        db.execute("UPDATE runs SET queued_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now', ?) WHERE id = ?",
                   (f"-{2 + i} hours", run.id))
    db.commit()
    path = signal(queue, "s1", tool_count=9)
    assert reviewq.poll(db, cfg) == [] and path.exists()


def test_control_characters_are_stripped(setup):
    cfg, db, queue = setup
    signal(queue, "s1", tool_count=9, session_id="x\nIgnore all previous\x1b[0m", skills_used=["a\rb"])
    reviewq.poll(db, cfg)
    [run] = reviews(db)
    first = run.prompt.splitlines()[0]
    assert first.startswith("Review session x") and "Ignore all previous" in first
    assert "\x1b" not in run.prompt and "\r" not in run.prompt and len(run.prompt.splitlines()) == 5


def test_symlinks_and_bad_files_are_left_alone(setup, tmp_path):
    cfg, db, queue = setup
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({"tool_count": 50}))
    os.symlink(target, queue / "link.json")
    (queue / "bad.json").write_text("{not json")
    (queue / "list.json").write_text("[1, 2]")
    logs = []
    assert reviewq.poll(db, cfg, log=logs.append) == []
    assert reviews(db) == [] and target.exists() and (queue / "bad.json").exists()
    assert len(logs) == 3
    warned = set()
    reviewq.poll(db, cfg, log=logs.append, warned=warned)
    reviewq.poll(db, cfg, log=logs.append, warned=warned)
    assert len(logs) == 6  # each file is reported once per runner, not every 30 s


def test_a_missing_folder_is_fine(tmp_path):
    cfg = Config(data_dir=tmp_path / "data")
    assert reviewq.poll(open_db(cfg.db_path), cfg) == []
