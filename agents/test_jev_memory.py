"""Offline tests for jev_turn, jev_memory and jevq. Jev replies are faked."""
import importlib.util
import json
import os
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import jev_memory  # noqa: E402
import jev_turn  # noqa: E402
import jevlib  # noqa: E402

spec = importlib.util.spec_from_file_location("jevq", HERE / "jevq.py")
jevq = importlib.util.module_from_spec(spec)
spec.loader.exec_module(jevq)

FACTS = [
    ("f1", '["environment"]', "The living-room TV is at 198.51.100.19 and runs TizenBrew."),
    ("f2", '["tool"]', "Tuya camera pan/tilt works via the Tuya IoT Core OpenAPI ptz_control command."),
    ("f3", '["consolidated"]', "Session consolidated: tv stuff"),
]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("NOVA_DATA_DIR", str(data))
    monkeypatch.setenv("NOVA_ENV_FILE", str(tmp_path / "no-env-file"))
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    con = sqlite3.connect(data / "memory.db")  # NOVA's memory file
    con.execute("CREATE TABLE memory_conclusions (id TEXT, content TEXT, tags TEXT)")
    con.execute("CREATE VIRTUAL TABLE memory_fts USING fts5(content, content_type, source_id, tokenize='porter ascii')")
    for fid, tags, content in FACTS:
        con.execute("INSERT INTO memory_conclusions VALUES (?,?,?)", (fid, content, tags))
        con.execute("INSERT INTO memory_fts VALUES (?,?,?)", (content, "conclusion", fid))
    con.commit()
    con.close()


def n(v):
    return {"type": "noul", "noul": v}


def test_candidates_use_acronyms_and_skip_bookkeeping():
    ids = [i for i, _ in jev_turn.candidates("the TV stopped working")]
    assert ids == ["f1"]  # "TV" counts (2 letters); the consolidated row is excluded


def test_turn_attaches_relevant_facts_and_skill(monkeypatch):
    monkeypatch.setenv("JEV_TURN", "on")
    monkeypatch.setattr(jev_turn, "skill_catalog", lambda: {"home-control": "Control the smart home"})

    def ask(state, questions, timeout=4.0):
        assert "rel::0" in questions and state["memory"]["F0"].startswith("Tuya")
        return {"trivial": n(0.02), "needs_context": n(0.9), "rel::0": n(0.95),
                "skill": {"type": "choice", "choice": "home-control", "confidence": 0.9},
                "skill_needed": n(0.8)}, {"input_tokens": 900}

    monkeypatch.setattr(jevlib, "ask", ask)
    r = jev_turn.analyze("Tuya camera pan tilt broke", "s1")
    assert r["facts"] and r["skill"] == "home-control"
    text = jev_turn.context_text(r, "home-gateway")
    assert "Tuya IoT Core" in text and "home-control" in text and "Repos/home-gateway.md" in text


def test_turn_trivial_attaches_nothing(monkeypatch):
    monkeypatch.setenv("JEV_TURN", "on")
    monkeypatch.setattr(jev_turn, "skill_catalog", lambda: {})
    monkeypatch.setattr(jevlib, "ask", lambda *a, **k: ({"trivial": n(0.97), "needs_context": n(0.8)}, {}))
    r = jev_turn.analyze("yes do it", "s1")
    assert jev_turn.context_text(r, "") is None


def test_turn_failure_returns_not_ok(monkeypatch):
    monkeypatch.setenv("JEV_TURN", "on")
    monkeypatch.setattr(jev_turn, "skill_catalog", lambda: {})

    def boom(*a, **k):
        raise jevlib.JevError("timeout")

    monkeypatch.setattr(jevlib, "ask", boom)
    assert jev_turn.analyze("anything at all here", "s1")["ok"] is False


def test_memory_gate_keep_duplicate_outdated(monkeypatch):
    monkeypatch.setenv("JEV_MEMORY", "on")
    facts = [{"content": "The TV moved to 198.51.100.25"}, {"content": "Asked about disk usage today"},
             {"content": "Tuya camera pan/tilt goes through the Tuya OpenAPI"}]

    def ask(state, questions, timeout=20.0):
        a = {}
        for q in questions:
            a[q] = n(0.1)
        a["lasting::0"], a["lasting::1"], a["lasting::2"] = n(0.8), n(0.05), n(0.8)
        a["replaces::0::0"] = n(0.92)
        dup = [q for q in questions if q.startswith("same::2::")]
        a[dup[0]] = n(0.9)
        return a, {"input_tokens": 1000}

    monkeypatch.setattr(jevlib, "ask", ask)
    v = jev_memory.gate(facts, "s1")
    assert v[0]["keep"] and v[0]["outdated"] == ["f1"]
    assert not v[1]["keep"] and not v[1]["duplicate"]
    assert not v[2]["keep"] and v[2]["duplicate"]


def test_memory_gate_off_and_errors(monkeypatch):
    monkeypatch.setenv("JEV_MEMORY", "off")
    assert jev_memory.gate([{"content": "x is y"}]) is None
    monkeypatch.setenv("JEV_MEMORY", "on")

    def boom(*a, **k):
        raise jevlib.JevError("http_500")

    monkeypatch.setattr(jevlib, "ask", boom)
    assert jev_memory.gate([{"content": "x is y"}]) is None


def test_session_triage(monkeypatch):
    monkeypatch.setenv("JEV_MEMORY", "shadow")
    monkeypatch.setattr(jevlib, "ask", lambda *a, **k: ({"worth": n(0.05)}, {}))
    assert jev_memory.session_worth("long boring session " * 20) is None  # shadow: logged, no effect
    monkeypatch.setenv("JEV_MEMORY", "on")
    assert jev_memory.session_worth("long boring session " * 20) == 0.05

    def boom(*a, **k):
        raise jevlib.JevError("timeout")

    monkeypatch.setattr(jevlib, "ask", boom)
    assert jev_memory.session_worth("x" * 300) is None  # failure → let the local model decide


def test_jevq_find_ranks_across_blocks(monkeypatch, capsys):
    monkeypatch.setattr(jevq, "BLOCK", 2)
    text = "alpha\nbeta\ngamma\ndelta\n"

    def ask(state, questions, timeout=15.0):
        ids = list(questions["where"]["criteria"])
        has = "L3" in ids
        probs = {i: (0.9 if i == "L3" else 0.1) for i in ids}
        return {"where": {"probabilities": probs}, "exists": n(0.95 if has else 0.1)}, {"input_tokens": 10}

    monkeypatch.setattr(jevlib, "ask", ask)
    jevq.find("gamma", text, top=1, context=0)
    out = capsys.readouterr().out
    assert "exists=0.95" in out and ">     3: gamma" in out


@pytest.mark.parametrize("args,code", [
    (["pick", "--question", "q", "--option", "a", "--option", "b"], 2),  # goes on to ask Jev, which has no key here
    (["check", "--question", "q"], 1),
])
def test_jevq_does_not_wait_on_an_agents_open_stdin(args, code, tmp_path):
    """An agent's shell gives its commands a socket nobody closes."""
    ours, theirs = socket.socketpair()
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "NOVA_DATA_DIR": str(tmp_path),
           "NOVA_ENV_FILE": str(tmp_path / "none")}
    with ours, theirs:
        done = subprocess.run([sys.executable, str(HERE / "jevq.py"), *args], stdin=theirs, env=env,
                              capture_output=True, text=True, timeout=10)
    assert done.returncode == code, done.stderr
