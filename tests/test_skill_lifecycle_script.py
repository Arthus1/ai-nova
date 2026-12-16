"""The skill-lifecycle skill's read-only planner (config/skills/skill-lifecycle/scripts/lifecycle.py)."""
import runpy
from datetime import date
from types import SimpleNamespace

import pytest

from nova.config import REPO_ROOT

SCRIPT = REPO_ROOT / "config" / "skills" / "skill-lifecycle" / "scripts" / "lifecycle.py"
TODAY = date(2026, 12, 12)


@pytest.fixture(scope="module")
def lc():
    return SimpleNamespace(**runpy.run_path(str(SCRIPT)))  # no __pycache__ in the shipped folder


def make(root, name, stats="", status="active", description="x", domain="d"):
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n{stats}---\nbody\n")
    return {"id": name, "source": "user", "status": status, "domain": domain, "description": description,
            "path": str(folder / "SKILL.md")}


def stats(last, count=None):
    return f"execution_stats:\n  last_used: {last}\n" + (f"  use_count: {count}\n" if count is not None else "")


def names(rows):
    return [r["name"] for r in rows]


def test_user_skills_follow_the_thresholds(lc, tmp_path):
    skills = [
        make(tmp_path, "fresh", stats("'2026-12-01'", 0)),
        make(tmp_path, "stale", stats("'2026-10-13'", 2)),            # 60 days, quoted date
        make(tmp_path, "stale-date", stats("2026-10-13")),            # YAML date, no use_count
        make(tmp_path, "grace", stats("'2026-10-12'", 11)),           # 61 days, used 3+ times
        make(tmp_path, "grace-over", stats("'2026-09-13'", 11)),      # 90 days
        make(tmp_path, "old-inactive", stats("'2026-08-14'", 1), status="inactive"),    # 120 days
        make(tmp_path, "young-inactive", stats("'2026-08-15'", 1), status="inactive"),  # 119 days
        make(tmp_path, "gone", stats("'2020-01-01'", 0), status="archived"),
    ]
    plan = lc.plan(skills, [], TODAY)
    assert names(plan["to_inactive"]) == ["stale", "stale-date", "grace-over"]
    assert names(plan["to_archived"]) == ["old-inactive"]
    assert plan["backfill"] == [] and plan["errors"] == []
    assert plan["checked"] == 7


def test_pinned_absorbed_protected_and_linked_skills_are_left_alone(lc, tmp_path):
    old = stats("'2020-01-01'", 0)
    skills = [make(tmp_path / "s", n, old) for n in ("pinned", "merged", "dream")]
    make(tmp_path / "elsewhere", "linked")  # no execution_stats: still no backfill through a link
    (tmp_path / "s" / "linked").symlink_to(tmp_path / "elsewhere" / "linked")
    skills.append({"id": "linked", "source": "user", "status": "active", "domain": "d", "description": "",
                   "path": str(tmp_path / "s" / "linked" / "SKILL.md")})
    usage = [{"skill_name": "pinned", "pinned": 1}, {"skill_name": "merged", "absorbed_into": "other"}]
    plan = lc.plan(skills, usage, TODAY)
    assert plan["to_inactive"] == plan["to_archived"] == plan["backfill"] == []
    assert plan["skipped"] == {"pinned": "pinned", "merged": "absorbed into other", "dream": "protected",
                               "linked": "link"}


def test_missing_stats_are_backfilled_and_broken_files_reported(lc, tmp_path):
    skills = [make(tmp_path, "none"), make(tmp_path, "undated", stats("soon", 1)),
              make(tmp_path, "broken", "bad: [\n"), make(tmp_path, "odd", stats("2026-01-01", "abc"))]
    plan = lc.plan(skills, [], TODAY)
    assert names(plan["backfill"]) == ["none", "undated"]
    assert names(plan["errors"]) == ["broken", "odd"]


def test_a_plugin_is_archived_only_when_every_skill_is_old_and_tracked(lc):
    def skill(plugin, name, **extra):
        return {"id": f"{plugin}:{name}", "name": name, "source": "plugin", "plugin": f"{plugin}@m",
                "status": "active", "domain": "plugins", "description": "", "path": f"/p/{name}/SKILL.md", **extra}
    skills = [skill("old", "a"), skill("old", "b"), skill("half", "a"), skill("half", "b"),
              skill("untracked", "a"), skill("synced", "a", pluginSynced=True), skill("off", "a", status="archived")]
    last = {"old:a": "2026-01-01T00:00:00Z", "old:b": "2026-01-01T00:00:00Z", "half:a": "2026-01-01T00:00:00Z",
            "half:b": "2026-12-01T00:00:00Z", "synced:a": "2026-01-01T00:00:00Z", "off:a": "2026-01-01T00:00:00Z"}
    plan = lc.plan(skills, [{"skill_name": k, "last_used_at": v} for k, v in last.items()], TODAY)
    assert [p["plugin"] for p in plan["plugins_to_archive"]] == ["old@m"]


def test_overlapping_inactive_skills_are_offered_for_a_merge(lc, tmp_path):
    s = stats("'2026-11-30'", 1)
    text = "resize pictures and convert image formats quickly"
    skills = [make(tmp_path, "img-a", s, "inactive", text), make(tmp_path, "img-b", s, "inactive", text + " now"),
              make(tmp_path, "other", s, "inactive", "deploy kubernetes clusters"),
              make(tmp_path, "busy", stats("'2026-11-30'", 50), "inactive", text),
              make(tmp_path, "elsewhere", s, "inactive", text, domain="e")]
    assert lc.plan(skills, [], TODAY)["merge_candidates"] == [["img-a", "img-b"]]
