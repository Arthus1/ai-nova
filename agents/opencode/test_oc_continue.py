"""Offline tests for oc-continue (handover from a Claude Code transcript)."""
import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location("oc_continue", Path(__file__).with_name("oc-continue.py"))
oc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(oc)


def write_session(tmp_path, cwd):
    d = tmp_path / "projects" / oc.re.sub(r"[^A-Za-z0-9]", "-", cwd)
    d.mkdir(parents=True)
    rows = [
        {"type": "user", "timestamp": "t1", "message": {"content": "Add CSV export to the runs page"}},
        {"type": "user", "timestamp": "t1", "message": {"content": "<system-reminder>noise</system-reminder>"}},
        {"type": "assistant", "timestamp": "t2", "message": {"content": [
            {"type": "text", "text": "Adding the button."},
            {"type": "tool_use", "name": "Edit", "input": {"file_path": "/repo/src/runs.tsx"}},
            {"type": "tool_use", "name": "Bash", "input": {"command": "npm test -- runs\nsecond line"}},
            {"type": "tool_use", "name": "TodoWrite", "input": {"todos": [
                {"status": "completed", "content": "button"}, {"status": "pending", "content": "tests"}]}},
        ]}},
        {"type": "user", "timestamp": "t3", "message": {"content": [{"type": "text", "text": "also add a header row"}]}},
    ]
    f = d / "abc-123.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in rows))
    return f


def test_handover_from_latest_session(tmp_path, monkeypatch):
    monkeypatch.setattr(oc, "PROJECTS", tmp_path / "projects")
    cwd = "/home/me/my.project"
    write_session(tmp_path, cwd)
    path = oc.find_session(cwd, None)
    assert path and path.stem == "abc-123"
    h = oc.build_handover(path, cwd)
    assert "Add CSV export" in h and "also add a header row" in h and "noise" not in h
    assert "/repo/src/runs.tsx" in h and "`npm test -- runs`" in h and "second line" not in h
    assert "[completed] button" in h and "[pending] tests" in h
    assert "abc-123" in h and cwd in h  # ids and paths stay readable


def test_scrub_masks_secrets_only():
    text = ("token=abcdef123456789 sk-ant-api03-abcdefghijklmnop and a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2 "
            "but keep b1b6c699-f907-4866-85cd-bb6f59b64661, 192.0.2.41, 2026-10-28 and /home/me/x.py")
    out = oc.scrub(text)
    assert "abcdef123456789" not in out and "sk-ant-api03" not in out and "a1b2c3d4e5f6" not in out
    for keep in ("b1b6c699-f907-4866-85cd-bb6f59b64661", "192.0.2.41", "2026-10-28", "/home/me/x.py"):
        assert keep in out


def test_missing_session(tmp_path, monkeypatch):
    monkeypatch.setattr(oc, "PROJECTS", tmp_path / "projects")
    assert oc.find_session("/nowhere", None) is None
