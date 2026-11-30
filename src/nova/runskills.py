"""Skills a run can use: the picker's list with one-line summaries, and several skills per run.

A run keeps its skills in the `skill` column, comma-joined in order ("brain,dream"); skill ids never
contain a comma (plugin skills are "plugin:name").
"""

from __future__ import annotations

import re

from . import skills
from .config import Config

MAX_SKILLS = 5
SUMMARY_CHARS = 120
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"'(])")
_TRIGGERS = re.compile(r"^(MUST run|Use when (the user|asked)|Trigger(ed|s)? (with|on|when)|Triggers:)", re.I)


def summary(description: str) -> str:
    """What a skill does, in one line: the trigger phrases and keyword tails are left out."""
    text = re.sub(r"\s+", " ", description or "").strip()
    text = text.split(" - ", 1)[0].strip()  # "… - trigger words" tails from the skill index
    sentences = [s.strip() for s in _SENTENCE.split(text) if s.strip()]
    useful = [s for s in sentences if len(re.findall(r"\"[^\"]+\"", s)) < 2 and not _TRIGGERS.match(s)]
    first = (useful or sentences or [""])[0]
    if len(first) <= SUMMARY_CHARS:
        return first
    cut = first[:SUMMARY_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:")
    return cut + "…"


def catalog(cfg: Config) -> list[dict]:
    """Skills a run can be asked to use: active or inactive, never archived or quarantined."""
    found = []
    for s in skills.list_skills(skills.Folders.from_config(cfg)):
        if s.get("status") not in ("active", "inactive") or s.get("quarantined"):
            continue
        found.append({"id": s["id"], "name": s["name"], "summary": summary(s.get("description", "")),
                      "source": s.get("source", "user"), "status": s["status"]})
    return sorted(found, key=lambda s: (s["source"] != "user", s["id"]))


def join(ids: list[str]) -> str | None:
    return ",".join(ids) or None


def split(value: str | None) -> list[str]:
    return [s for s in (value or "").split(",") if s]
