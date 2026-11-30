"""Jev decides whether a finished session is worth a self-improvement review (session-end hook).

JEV_REVIEW=off|shadow|on. Today's rule queues a review when a session used 5+ tools or hit
an error, which catches most long but routine sessions. In shadow the old rule still decides
and Jev's opinion is logged next to it; on, Jev decides and the old rule is the fallback when
Jev is unavailable.

What is sent: the first and last few things you typed (each ≤400 chars, redacted), the last
thing the agent said (≤600 chars, redacted), tool and error counts and the names of skills used.
Never tool output, files or paths.
"""
from __future__ import annotations

import json
import time

import jevlib

FEATURE = "review"
D = jevlib.DATA_NOTE

QUESTIONS = {
    "corrected": {"type": "noul", "instructions": "In `your_messages`, did the person correct the agent, say it did "
                  "something wrong, or have to repeat an instruction it ignored?" + D,
                  "criteria": {"true": "The person corrected the agent or repeated an ignored instruction.",
                               "false": "The person only asked, approved or moved on."}},
    "discovered": {"type": "noul", "instructions": "Does the session (`your_messages`, `agent_last_message`) show the "
                   "agent finding a fix, workaround or fact that was not obvious at the start and would save time "
                   "next time?" + D,
                   "criteria": {"true": "Something non-obvious was found that is worth remembering.",
                                "false": "Nothing new: the answer was known or routine."}},
    "skill_problem": {"type": "noul", "instructions": "Is there a sign that a skill in `skills_used` gave wrong, "
                      "outdated or incomplete instructions in this session?" + D,
                      "criteria": {"true": "A skill's instructions had to be worked around or turned out wrong.",
                                   "false": "No skill problem shows, or no skill was used."}},
    "routine": {"type": "noul", "instructions": "Was this a routine session (a quick question, a status check, a "
                "one-off command, a small edit) with nothing a future session could learn from?" + D,
                "criteria": {"true": "Routine; nothing to learn.", "false": "There is something to learn from it."}},
}


def excerpts(transcript: str) -> tuple[list[str], str]:
    """(things the person typed, last thing the agent said) from a Claude Code JSONL transcript."""
    typed: list[str] = []
    last_agent = ""
    try:
        fh = open(transcript, encoding="utf-8", errors="replace")
    except OSError:
        return [], ""
    with fh:
        for line in fh:
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            msg = obj.get("message") or {}
            content = msg.get("content")
            if obj.get("type") == "user" and isinstance(content, str):
                text = content.strip()
                if text and not text.startswith("<"):  # skip hook/system/command wrappers
                    typed.append(text)
            elif obj.get("type") == "assistant" and isinstance(content, list):
                texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
                if any(t.strip() for t in texts):
                    last_agent = "\n".join(texts).strip()
    return typed, last_agent


def decide(a: dict) -> bool:
    if jevlib.noul(a, "corrected") >= 0.6 or jevlib.noul(a, "skill_problem") >= 0.6:
        return True
    if jevlib.noul(a, "discovered") >= 0.7:
        return True
    return False


def should_review(transcript: str, tool_count: int, skills: list[str], had_errors: bool, session: str) -> bool:
    """The queue decision. Never raises."""
    heuristic = tool_count >= 5 or had_errors
    mode = jevlib.mode(FEATURE)
    if mode == "off":
        return heuristic
    entry: dict = {"mode": mode, "session": session[:8], "heuristic": heuristic, "tool_count": tool_count,
                   "had_errors": had_errors, "called": False}
    typed, last_agent = excerpts(transcript)
    jev_says = None
    if not typed:
        entry["skipped"] = "no_user_messages"
    elif not jevlib.api_key():
        entry["skipped"] = "no_key"
    elif not jevlib.under_cap(FEATURE, 100):
        entry["skipped"] = "daily_cap"
    else:
        picked = typed[:3] + typed[-3:] if len(typed) > 6 else typed
        state = {
            "your_messages": [jevlib.redact(t, 400) for t in picked],
            "messages_total": len(typed),
            "agent_last_message": jevlib.redact(jevlib.tail(last_agent, 600), 700) or "(none)",
            "tools_used": tool_count,
            "tool_errors": had_errors,
            "skills_used": skills or [],
        }
        entry["called"] = True
        t0 = time.monotonic()
        try:
            answers, usage = jevlib.ask(state, QUESTIONS, timeout=5.0)
            jev_says = decide(answers)
            entry.update({k: answers[k]["noul"] for k in QUESTIONS}
                         | {"jev": jev_says, "latency_ms": round((time.monotonic() - t0) * 1000),
                            "input_tokens": usage.get("input_tokens")})
        except (jevlib.JevError, KeyError, ValueError, TypeError) as exc:
            entry["error"] = str(exc) or type(exc).__name__
    final = jev_says if (mode == "on" and jev_says is not None) else heuristic
    jevlib.log(FEATURE, entry | {"queued": final})
    return final
