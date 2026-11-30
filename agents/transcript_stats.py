"""Stats from a Claude Code transcript (used by the session-end hook).

Skills count as used only when actually invoked (Skill tool call, or a /skill-name
slash command), not when merely mentioned.
"""

from __future__ import annotations

import json
import re

SLASH_CMD = re.compile(r"<command-name>/?([A-Za-z0-9_.:-]+)</command-name>")


def stats(path: str) -> tuple[int, list[str], bool]:
    """(distinct tools used, skills invoked, had tool errors)"""
    tools: set[str] = set()
    skills: set[str] = set()
    errors = False
    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return 0, [], False
    with fh:
        for line in fh:
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            content = (obj.get("message") or {}).get("content")
            if isinstance(content, str):
                skills.update(m.split(":")[-1] for m in SLASH_CMD.findall(content))
                continue
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    name = str(block.get("name") or "")
                    tools.add(name)
                    if name == "Skill":
                        skill = str((block.get("input") or {}).get("skill") or "")
                        if skill:
                            skills.add(skill.split(":")[-1])
                elif block.get("type") == "tool_result" and block.get("is_error"):
                    errors = True
                elif block.get("type") == "text":
                    skills.update(m.split(":")[-1] for m in SLASH_CMD.findall(str(block.get("text") or "")))
    return len(tools), sorted(skills), errors
