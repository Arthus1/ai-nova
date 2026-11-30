from datetime import datetime

import pytest

from nova import backlog
from nova.backlog import BacklogConfig, BacklogError

CFG = BacklogConfig(["Work", "Home", "Other"], "Other")

FILE = """---
tags: [backlog, ai-brain]
type: backlog
---

# Backlog
- [x] on the run page the duration should be in minutes
- [ ] Test the local EE
  ask Jan about the image
\tand the registry
- [ ] Fix the python version <!-- jira:PROJ-17219 --> <!-- cat:Home -->
* [X] star bullet done

Someday/maybe tasks.

# Later
- [ ] not in the backlog section
"""


def texts(text):
    return [i.text for i in backlog.parse(text, CFG)]


def test_parse_reads_the_backlog_format():
    items = backlog.parse(FILE, CFG)
    assert [(i.text, i.done, i.category) for i in items] == [
        ("on the run page the duration should be in minutes", True, "Other"),
        ("Test the local EE", False, "Other"),
        ("Fix the python version", False, "Home"),
        ("star bullet done", True, "Other"),
    ]
    assert items[1].notes == "ask Jan about the image\nand the registry"
    assert items[2].jira == "PROJ-17219" and items[2].index == 10
    assert backlog.parse(FILE.replace("\n", "\r\n"), CFG)[2].jira == "PROJ-17219"
    assert backlog.parse("no heading\n- [ ] x\n", CFG) == []


def test_add_goes_after_the_last_task_block():
    out = backlog.add(FILE, "New thing", "Home", CFG, "a note")
    lines = out.split("\n")
    i = lines.index("- [ ] New thing <!-- cat:Home -->")
    assert lines[i - 1] == "* [X] star bullet done" and lines[i + 1] == "  a note"
    assert texts(out)[-1] == "New thing"


def test_add_to_an_empty_file_or_a_file_without_the_section():
    out = backlog.add("", "First", "Other", CFG)
    assert out.startswith("---\ntags: [backlog, ai-brain]\ntype: backlog\n") and texts(out) == ["First"]
    out = backlog.add("# Notes\nsomething\n", "First", "Other", CFG)
    assert out.endswith("\n# Backlog\n\n- [ ] First") and texts(out) == ["First"]


def test_update_patches_and_keeps_what_is_not_patched():
    out = backlog.update(FILE, 7, CFG, done=True)
    item = backlog.parse(out, CFG)[1]
    assert item.done and item.notes == "ask Jan about the image\nand the registry"
    out = backlog.update(FILE, 10, CFG, text="Fix it", notes="", category="Other")
    item = backlog.parse(out, CFG)[2]
    assert (item.text, item.notes, item.jira, item.category) == ("Fix it", None, "PROJ-17219", "Other")
    assert "- [ ] Fix it <!-- jira:PROJ-17219 -->\n" in out
    with pytest.raises(BacklogError):
        backlog.update(FILE, 8, CFG, done=True)  # a note line, not a task
    with pytest.raises(BacklogError):
        backlog.update(FILE, 7, CFG, text="  ")


def test_delete_takes_the_notes_with_it():
    out = backlog.delete(FILE, 7, CFG)
    assert "Test the local EE" not in out and "ask Jan" not in out and "registry" not in out
    assert len(backlog.parse(out, CFG)) == 3


def test_move_by_one_and_refuse_at_the_ends():
    assert texts(backlog.move(FILE, 7, "up", CFG))[:2] == ["Test the local EE", "on the run page the duration should be in minutes"]
    # down moves exactly one place
    assert texts(backlog.move(FILE, 6, "down", CFG))[:2] == ["Test the local EE", "on the run page the duration should be in minutes"]
    moved = backlog.move(FILE, 10, "top", CFG)
    assert texts(moved)[0] == "Fix the python version"
    assert "  ask Jan about the image\n\tand the registry" in moved  # notes travel with their task
    with pytest.raises(BacklogError, match="top"):
        backlog.move(FILE, 6, "up", CFG)
    with pytest.raises(BacklogError, match="bottom"):
        backlog.move(FILE, 11, "down", CFG)


def test_config_parse_and_categories():
    assert backlog.parse_config(None) == CFG
    cfg = backlog.parse_config("---\ndefaultCategory: Other\ncategories:\n  - A\n  - B\n  - A\n---\n")
    assert cfg == BacklogConfig(["A", "B"], "B")  # a default not in the list falls back to the last
    added = backlog.add_category(CFG, " RH403 ")
    assert added.categories[-1] == "RH403"
    with pytest.raises(BacklogError, match="already exists"):
        backlog.add_category(CFG, "home")
    with pytest.raises(BacklogError):
        backlog.add_category(CFG, "bad <!-- name")
    removed = backlog.remove_category(CFG, "Other")
    assert removed == BacklogConfig(["Work", "Home"], "Work")
    with pytest.raises(BacklogError, match="last"):
        backlog.remove_category(BacklogConfig(["Only"], "Only"), "Only")
    text = backlog.config_text(added)
    assert backlog.parse_config(text) == added and "type: backlog-config" in text


NOW = datetime(2026, 11, 18, 9, 30)


def test_daily_note_name():
    assert backlog.daily_note_name(NOW) == "Daily Notes/November 18th, 2026.md"
    assert backlog.daily_note_name(datetime(2026, 11, 1)) == "Daily Notes/November 1st, 2026.md"
    assert backlog.daily_note_name(datetime(2026, 11, 12)) == "Daily Notes/November 12th, 2026.md"
    assert backlog.daily_note_name(datetime(2026, 11, 22)) == "Daily Notes/November 22nd, 2026.md"


def test_add_to_today():
    item = backlog.parse(FILE, CFG)[2]
    new, skipped = backlog.add_to_today(None, item, NOW)
    assert not skipped and "# Daily Goals\n\n- [ ] Fix the python version (PROJ-17219)\n\n# Summary" in new
    note = "# Thoughts\n\n# Daily Goals\n- [x] one\n- [ ] two\n\n# Summary\n"
    out, _ = backlog.add_to_today(note, backlog.parse(FILE, CFG)[1], NOW)
    assert "- [ ] two\n- [ ] Test the local EE\n  ask Jan about the image\n  and the registry\n\n# Summary" in out
    assert backlog.add_to_today(out, backlog.parse(FILE, CFG)[1], NOW) == (out, True)
    out, _ = backlog.add_to_today("# Thoughts\nhi\n", item, NOW)
    assert out.endswith("\n# Daily Goals\n\n- [ ] Fix the python version (PROJ-17219)")


def test_move_to_a_position_for_drag_and_drop():
    # 0 = first place; the moved task's notes travel with it
    out = backlog.move(FILE, 7, "to", CFG, position=3)
    assert texts(out) == ["on the run page the duration should be in minutes", "Fix the python version",
                          "star bullet done", "Test the local EE"]
    assert "* [X] star bullet done\n- [ ] Test the local EE\n  ask Jan about the image\n\tand the registry\n" in out
    assert texts(backlog.move(FILE, 11, "to", CFG, position=0))[0] == "star bullet done"
    assert backlog.move(FILE, 7, "to", CFG, position=1) == FILE  # already there
    with pytest.raises(BacklogError):
        backlog.move(FILE, 7, "to", CFG, position=9)
