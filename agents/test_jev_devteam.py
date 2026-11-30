"""Offline tests for the dev-team Jev helpers: jev-step snapshots and jev-triage."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import jevlib  # noqa: E402


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


step, triage = load("jev-step"), load("jev-triage")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NOVA_ENV_FILE", str(tmp_path / "no-env-file"))
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")


def n(v):
    return {"type": "noul", "noul": v}


def test_snapshot_ignores_preexisting_changes(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    subprocess.run(["git", "init", "-q"], check=True)
    (repo / "old.txt").write_text("a")
    subprocess.run(["git", "add", "."], check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "i"], check=True)
    (repo / "old.txt").write_text("unrelated work in progress")  # dirty before the task
    (repo / "notes.md").write_text("untracked, unrelated")
    assert step.take_snapshot("t1", "HEAD")["already_changed"] == 2
    assert step.changed_since("t1", "HEAD") == []
    (repo / "src.py").write_text("print(1)")  # the task's own change
    (repo / "notes.md").write_text("edited during the task")
    assert sorted(step.changed_since("t1", "HEAD")) == ["notes.md", "src.py"]
    assert step.changed_since("missing", "HEAD") is None
    monkeypatch.setattr(jevlib, "ask", lambda *a, **k: (_ for _ in ()).throw(jevlib.JevError("x")))
    out = step.step("add src", ["true"], ["src.py"], "sonnet", 1, True, "", "HEAD", 30, since="t1")
    assert out["evidence"]["out_of_scope"] == ["notes.md"]  # old.txt (pre-existing) is not blamed


def test_triage(tmp_path, monkeypatch):
    (tmp_path / "a.py").write_text("\n".join(f"line {i}" for i in range(1, 41)))
    findings = ["a.py:20 — high: injection", "a.py:5 — low: rename x", "no location: vague worry"]
    assert "20: line 20" in triage.code_for(findings[0], tmp_path)
    assert triage.code_for("../outside.txt:1 x", tmp_path) == "(file not found)"

    def ask(state, questions, timeout=15.0):
        assert set(state["findings"]) == {"F0", "F1", "F2"}
        c = lambda ch, cf: {"type": "choice", "choice": ch, "confidence": cf}  # noqa: E731
        return {"real::0": n(0.9), "verdict::0": c("fix_now", 0.8), "real::1": n(0.5), "verdict::1": c("reject", 0.85),
                "real::2": n(0.5), "verdict::2": c("accept_risk", 0.4)}, {}

    monkeypatch.setattr(jevlib, "ask", ask)
    out = triage.triage("task", findings, tmp_path)
    assert [o["verdict"] for o in out] == ["fix_now", "reject", "decide_yourself"]
    assert triage.split_findings("- a\n- b\n") == ["a", "b"]
    assert json.dumps(out)
