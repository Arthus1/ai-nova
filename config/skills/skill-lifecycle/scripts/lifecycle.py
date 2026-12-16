#!/usr/bin/env python3
"""Plan the weekly skill lifecycle pass. Read-only: prints JSON saying what is due; the agent applies it
through NOVA's API. Env overrides: NOVA_URL, NOVA_DATA_DIR (where the token lives)."""
import json
import os
import re
import sys
import urllib.request
from datetime import date, datetime
from itertools import combinations
from pathlib import Path

import yaml

TO_INACTIVE = 60   # days since last use
GRACE = 30         # extra days for skills used 3 times or more
TO_ARCHIVED = 120  # days since last use
PROTECTED = {"brain", "dream", "health-check", "backup", "skill-lifecycle", "self-improvement-review",
             "memory-observe", "memory-consolidate", "memory-sync"}


def as_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def stats_of(path):
    """`execution_stats` from a SKILL.md; raises when the frontmatter cannot be parsed."""
    parts = Path(path).read_text(encoding="utf-8").split("---", 2)
    if len(parts) < 3:
        raise ValueError("no frontmatter")
    stats = (yaml.safe_load(parts[1]) or {}).get("execution_stats")
    return stats if isinstance(stats, dict) else {}


def overlap(a, b):
    """Share of the shorter description's words that the other one also has."""
    wa, wb = (set(re.findall(r"[a-z]{4,}", text.lower())) for text in (a, b))
    return len(wa & wb) / min(len(wa), len(wb)) if wa and wb else 0.0


def plan(skills, usage, today):
    tracked = {u["skill_name"]: u for u in usage}
    out = {"checked": 0, "to_inactive": [], "to_archived": [], "backfill": [], "plugins_to_archive": [],
           "merge_candidates": [], "skipped": {}, "errors": []}
    inactive, plugins = [], {}
    for skill in skills:
        if skill["status"] == "archived" or skill.get("quarantined"):
            continue
        name, path = skill["id"], skill["path"]
        row = tracked.get(name) or {}
        if skill["source"] == "plugin":
            if not skill.get("pluginSynced"):  # synced plugins can only be turned off at claude.ai
                last = None if row.get("pinned") else as_date(row.get("last_used_at"))
                plugins.setdefault(skill["plugin"], []).append((path, last))
            continue
        out["checked"] += 1
        reason = ("protected" if name in PROTECTED else "pinned" if row.get("pinned")
                  else f"absorbed into {row['absorbed_into']}" if row.get("absorbed_into")
                  else "link" if Path(path).parent.is_symlink() else None)
        if reason:
            out["skipped"][name] = reason
            continue
        try:
            stats = stats_of(path)
            count = int(stats.get("use_count") or 0)
        except (OSError, ValueError, TypeError, AttributeError, yaml.YAMLError) as exc:
            out["errors"].append({"name": name, "path": path, "error": " ".join(str(exc).split())[:200]})
            continue
        last = as_date(stats.get("last_used"))
        if last is None:
            out["backfill"].append({"name": name, "path": path, "execution_stats": stats})
            continue
        days = (today - last).days
        due = {"name": name, "path": path, "last_used": last.isoformat(), "days": days, "use_count": count}
        if skill["status"] == "inactive":
            if days >= TO_ARCHIVED:
                out["to_archived"].append(due)
            else:
                inactive.append((skill, count))
        elif days >= TO_INACTIVE + (GRACE if count >= 3 else 0):
            out["to_inactive"].append(due)
    for key, members in plugins.items():
        if all(last and (today - last).days >= TO_ARCHIVED for _, last in members):
            out["plugins_to_archive"].append({"plugin": key, "path": members[0][0], "skills": len(members)})
    for (a, count_a), (b, count_b) in combinations(inactive, 2):
        if a["domain"] == b["domain"] and count_a + count_b < 5 and overlap(a["description"], b["description"]) > 0.5:
            out["merge_candidates"].append([a["id"], b["id"]])
    return out


def fetch(path):
    base = os.environ.get("NOVA_URL", "http://127.0.0.1:4700")
    data_dir = Path(os.environ.get("NOVA_DATA_DIR") or Path.home() / ".local/share/nova")
    request = urllib.request.Request(base + path, headers={"X-Nova-Token": (data_dir / "secret").read_text().strip()})
    with urllib.request.urlopen(request, timeout=30) as answer:
        return json.load(answer)


if __name__ == "__main__":
    try:
        found, used = fetch("/api/skills"), fetch("/api/skills/usage")["usage"]
    except OSError as exc:
        sys.exit(f"NOVA did not answer: {exc}")
    print(json.dumps(plan(found, used, date.today()), indent=1, ensure_ascii=False))
