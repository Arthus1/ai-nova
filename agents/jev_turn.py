"""Per-message context from Jev (prompt-submit hook): relevant memory + one skill hint.

JEV_TURN=off|shadow|on. One Jev request per message, fan-out style:
  - `trivial`: is the message just "ok / yes / thanks / go ahead"?  → no reminder at all
  - `needs_context`: does it depend on this person's own setup or past work?
  - `rel::<id>`: for each of ≤40 memory facts found by a local full-text search (OR over the
    message's keywords), would this fact help with the message?  (TypeSafe "Classifying RAG
    passages" pattern: relevance per candidate, decided in code)
  - `skill` + `skill_needed`: which installed skill fits, and does any?  (TypeSafe "Skill
    suggestion" pattern, one stage)

On, the hook attaches the relevant facts (≤6) and the skill hint, and tells Claude memory is
already searched, so it does not spend a memory_search round trip (and its tokens) on every
message. Shadow logs the decision and keeps the old reminder. Any failure → old reminder.

Sent to Jev: the message (redacted, ≤2000 chars), candidate facts (≤300 chars each), skill
names + descriptions. The memory database is read locally (read-only).
"""
from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path

import jevlib

FEATURE = "turn"
D = jevlib.DATA_NOTE
MAX_CANDIDATES = 40
MAX_FACTS = 6
REL_AT = 0.6
SKILL_AT = 0.6
STOP = set("""a an and are as at be but by can could do does for from get got have how i if in into is it
its let me my no not now of on or our please should so that the then there these this to up us use was we
what when where which who why will with would you your yes ok okay thanks thank also just like make want need
check run add fix help after before change changed moved old new no longer work works working again still
some any all more most other same see show tell know think try sure today yesterday tomorrow time thing things
been being has had did done going went come came keep set put take give look looks way well very really much
one two first last next only than too via per its it's i'm don't can't""".split())
_WORDS = re.compile(r"[a-z0-9][a-z0-9_-]+")


def _db_path() -> Path:
    """NOVA's memory database (MEMORY_DB overrides it)."""
    value = jevlib.setting("MEMORY_DB")
    return Path(value).expanduser() if value else jevlib.data_dir() / "memory.db"


def candidates(prompt: str, limit: int = MAX_CANDIDATES) -> list[tuple[str, str]]:
    """Memory facts sharing words with the prompt (FTS5 OR query, best bm25 first)."""
    # 2+ characters so acronyms (TV, HA, IP) count; bare numbers only from 3 digits (IPs, ports, years)
    words = [w for w in _WORDS.findall(prompt.lower())
             if w not in STOP and not (w.isdigit() and len(w) < 3) and not (len(w) == 2 and w.isdigit())]
    words = list(dict.fromkeys(words))[:24]
    if not words:
        return []
    query = " OR ".join('"' + w.replace('"', "") + '"' for w in words)
    try:
        con = sqlite3.connect(f"file:{_db_path()}?mode=ro", uri=True, timeout=2)
        rows = con.execute(
            "SELECT c.id, c.content FROM memory_fts f JOIN memory_conclusions c ON c.id = f.source_id "
            "WHERE memory_fts MATCH ? AND c.tags NOT LIKE '%consolidated%' AND c.tags NOT LIKE '%user_model%' "
            "ORDER BY bm25(memory_fts) LIMIT ?", (query, limit)).fetchall()
        con.close()
    except sqlite3.Error:
        return []
    return [(r[0], r[1]) for r in rows]


def skill_catalog() -> dict[str, str]:
    """name → description for skills Claude can load (user skills + plugin skills)."""
    out: dict[str, str] = {}
    roots = [Path.home() / ".claude/skills"]
    for root in roots:
        if not root.is_dir():
            continue
        for md in sorted(root.glob("*/SKILL.md")):
            name, desc = _frontmatter(md)
            if name and desc and name not in ("using-superpowers",):
                out[name] = desc[:220]
    try:
        import json as _j
        plugins = _j.loads((Path.home() / ".claude/plugins/installed_plugins.json").read_text()).get("plugins", {})
        for key, recs in plugins.items():
            pdir = Path(recs[0]["installPath"])
            for md in sorted(pdir.glob("skills/*/SKILL.md")):
                name, desc = _frontmatter(md)
                if name and desc:
                    out[f"{key.split('@')[0]}:{name}"] = desc[:220]
    except (OSError, ValueError, KeyError, IndexError):
        pass
    return out


def _frontmatter(md: Path) -> tuple[str, str]:
    try:
        text = md.read_text(errors="replace")
    except OSError:
        return "", ""
    if not text.startswith("---"):
        return "", ""
    head = text.split("---", 2)[1] if text.count("---") >= 2 else ""
    name = re.search(r"(?m)^name:\s*(.+)$", head)
    desc = re.search(r"(?ms)^description:\s*(?:>-?|\|-?)?\s*(.+?)(?=^\S[^:\n]*:|\Z)", head)
    clean = re.sub(r"\s+", " ", desc.group(1)).strip().strip("'\"") if desc else ""
    return (name.group(1).strip().strip("'\"") if name else ""), clean


def questions(cands: list[tuple[str, str]], skills: dict[str, str]) -> dict:
    q: dict = {
        "trivial": {"type": "noul", "instructions": "Is `message` only an acknowledgement, a thanks, a yes/no "
                    "reply or a short go-ahead, with no new task or question in it?" + D,
                    "criteria": {"true": "Nothing new is asked: e.g. 'ok', 'yes do it', 'thanks', 'go ahead'.",
                                 "false": "It asks a question or gives a task, however short."}},
        "needs_context": {"type": "noul", "instructions": "Does doing what `message` asks depend on facts about "
                          "this person's own machine, projects, tools, preferences or past work, rather than on "
                          "general knowledge?" + D,
                          "criteria": {"true": "Their own setup or history matters to the answer.",
                                       "false": "Anyone's general knowledge would do."}},
    }
    for i, _ in enumerate(cands):
        q[f"rel::{i}"] = {"type": "noul",
                          "instructions": f"Would the fact in `memory.F{i}` help with what `message` asks?" + D,
                          "criteria": {"true": "It is about the same project, tool, device or task, and knowing it "
                                               "would change or speed up the work.",
                                       "false": "It is about something else, or too general to matter here."}}
    if skills:
        q["skill"] = {"type": "choice", "instructions": "Which skill in `skills` is written for the task in "
                      "`message`?" + D, "criteria": {n: None for n in skills}}
        q["skill_needed"] = {"type": "noul", "instructions": "Is the task in `message` one that a specific skill in "
                             "`skills` is written to handle (not just loosely related)?" + D,
                             "criteria": {"true": "One skill in `skills` covers exactly this kind of task.",
                                          "false": "No skill covers it; it is ordinary work or a plain question."}}
    return q


def analyze(prompt: str, session: str) -> dict | None:
    """Decision dict (also logged), or None when off / not applicable. Never raises."""
    mode = jevlib.mode(FEATURE)
    prompt = prompt.strip()
    if mode == "off" or not prompt or prompt.startswith("<"):
        return None
    entry: dict = {"mode": mode, "session": session[:8], "called": False, "chars": len(prompt)}
    result = {"mode": mode, "ok": False}
    if not jevlib.api_key():
        entry["skipped"] = "no_key"
    elif not jevlib.under_cap(FEATURE, 400):
        entry["skipped"] = "daily_cap"
    else:
        cands = candidates(prompt)
        skills = skill_catalog()
        state = {"message": jevlib.redact(prompt, 2000),
                 "memory": {f"F{i}": jevlib.redact(c[1], 300) for i, c in enumerate(cands)} or "(no stored facts)",
                 "skills": skills}
        entry.update({"called": True, "candidates": len(cands), "skills": len(skills)})
        t0 = time.monotonic()
        try:
            a, usage = jevlib.ask(state, questions(cands, skills), timeout=4.0)
            rel = sorted(((jevlib.noul(a, f"rel::{i}"), i) for i in range(len(cands))), reverse=True)
            facts = [cands[i][1] for p, i in rel if p >= REL_AT][:MAX_FACTS]
            skill = ""
            if skills and jevlib.noul(a, "skill_needed") >= SKILL_AT:
                choice, conf = jevlib.choice(a, "skill")
                skill = choice if conf >= 0.4 else ""
            result.update({"ok": True, "trivial": jevlib.noul(a, "trivial"),
                           "needs_context": jevlib.noul(a, "needs_context"), "facts": facts, "skill": skill})
            entry.update({"latency_ms": round((time.monotonic() - t0) * 1000), "input_tokens": usage.get("input_tokens"),
                          "trivial": result["trivial"], "needs_context": result["needs_context"],
                          "facts": len(facts), "skill": skill})
        except (jevlib.JevError, KeyError, ValueError, TypeError) as exc:
            entry["error"] = str(exc) or type(exc).__name__
    jevlib.log(FEATURE, entry)
    return result


def context_text(result: dict, repo: str) -> str | None:
    """The text the hook attaches (mode on, Jev answered). None = attach nothing."""
    if result["trivial"] >= 0.7:  # "ok / yes / go ahead": the ongoing task already has its context
        return None
    lines = ["Brain (Jev pre-check): hot.md was loaded at session start."]
    if result["facts"]:
        lines.append(f"Memory: Jev already searched memory for this message — {len(result['facts'])} relevant "
                     "fact(s) below. Use them; call memory_search only if you need something they don't cover.")
        lines += [f"- {f}" for f in result["facts"]]
    elif result["needs_context"] >= 0.5:
        lines.append("Memory: no stored fact matched this message. Run memory_search only with a different "
                     "keyword if you expect one exists.")
    else:
        lines.append("Memory: not needed for this message (general task).")
    if repo:
        lines.append(f"Repo: read Repos/{repo}.md in the vault before planning.")
    if result["skill"]:
        lines.append(f"Skill hint (Jev): `{result['skill']}` fits this task — load it unless it plainly doesn't apply.")
    lines.append("In your first reply post: Brain: hot ✓ | Repos/<repo or n/a> | Memory ✓ (Jev N)")
    return "\n".join(lines)
