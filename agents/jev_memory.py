"""Memory write gate (TypeSafe "Simple memory system" cookbook, adapted).

The 6-hourly local memory pass (scripts/local-memory-agent.py) has a local model propose facts.
Before they are stored, one Jev request judges all of them together:

  - `lasting::i`     is new fact i a lasting fact worth remembering? (the cookbook's gate)
  - `same::i::j`     does existing fact j already say the same thing?        → skip as duplicate
  - `replaces::i::j` does new fact i make existing fact j outdated?          → delete the old one

JEV_MEMORY=off|shadow|on. Shadow: the pass behaves as before and the verdicts are logged.
On: facts that fail the gate are skipped, duplicates are skipped, and older facts Jev thinks
the new one makes outdated (≥0.85) are listed for the Claude review run to check and fix.
Nothing is deleted automatically: in testing Jev also flagged an unrelated fact, and an old
fact often holds several things of which only one changed.
Sent to Jev: the proposed facts and, for each, up to 4 similar stored facts (≤300 chars each).
"""
from __future__ import annotations

import time

import jevlib
from jev_turn import candidates

FEATURE = "memory"
D = jevlib.DATA_NOTE
KEEP_AT = 0.5
SAME_AT = 0.7
REPLACE_AT = 0.85
PER_FACT = 4


def _questions(n_new: int, existing: list[list[tuple[str, str]]]) -> dict:
    q: dict = {}
    for i in range(n_new):
        q[f"lasting::{i}"] = {
            "type": "noul",
            "instructions": f"Does `new.N{i}` state a lasting fact about this person, their machines, projects, "
            "tools or preferences that should change how future, unrelated sessions are handled?" + D,
            "criteria": {
                "true": "It stays true after this session: a setting, path, address, device, preference, decision, "
                "or a fix or workaround that will be needed again. A report that such a value changed counts: the "
                "new value is what stays true.",
                "false": "It is only about one session or moment (a one-off task, today's status, a temporary "
                "state), or it is general knowledge anyone has.",
            },
        }
        for j, _ in enumerate(existing[i]):
            q[f"same::{i}::{j}"] = {
                "type": "noul",
                "instructions": f"Does `existing.N{i}.E{j}` already state the same fact as `new.N{i}`?" + D,
                "criteria": {"true": "Same fact, possibly worded differently; storing the new one adds nothing.",
                             "false": "The new one adds or changes something, or they are about different things."},
            }
            q[f"replaces::{i}::{j}"] = {
                "type": "noul",
                "instructions": f"Does `new.N{i}` make `existing.N{i}.E{j}` outdated, so the older fact is no "
                "longer true?" + D,
                "criteria": {"true": "Same subject, and the new fact changes it: a new path, value, decision, "
                             "device or status that contradicts the old one.",
                             "false": "Both can be true at once, or they are about different things."},
            }
    return q


SKIP_BELOW = 0.2  # conservative: only clearly empty sessions skip the slow local model


def session_worth(text: str, source: str = "") -> float | None:
    """P(a session holds something worth remembering). Lets the memory pass skip the slow Ollama
    extraction for clearly empty sessions. None = no opinion (off, error). Never raises."""
    mode = jevlib.mode(FEATURE)
    if mode == "off" or not jevlib.api_key():
        return None
    q = {"worth": {
        "type": "noul",
        "instructions": "Does `session` contain anything worth remembering long-term about this person, their "
        "machines, projects, tools or preferences: a setting, path, device, decision, preference, or a fix or "
        "workaround that will be needed again?" + D,
        "criteria": {"true": "At least one lasting fact, decision or reusable fix appears in it.",
                     "false": "Only routine work, quick questions or status checks; nothing a future session needs."},
    }}
    t0 = time.monotonic()
    entry: dict = {"mode": mode, "kind": "session_worth", "source": source[:8], "called": True}
    try:
        a, usage = jevlib.ask({"session": jevlib.redact(jevlib.tail(text, 12000), 12100)}, q, timeout=8.0)
        p = jevlib.noul(a, "worth")
        entry.update({"worth": round(p, 3), "skip": mode == "on" and p < SKIP_BELOW,
                      "latency_ms": round((time.monotonic() - t0) * 1000), "input_tokens": usage.get("input_tokens")})
    except (jevlib.JevError, KeyError, ValueError, TypeError) as exc:
        entry["error"] = str(exc)
        p = None
    jevlib.log(FEATURE, entry)
    return p if mode == "on" else None


def gate(facts: list[dict], session: str = "") -> list[dict] | None:
    """One verdict per fact: {keep, duplicate, outdated: [ids], mode}. None when off or unavailable."""
    mode = jevlib.mode(FEATURE)
    if mode == "off" or not facts:
        return None
    entry: dict = {"mode": mode, "session": session[:8], "facts": len(facts), "called": False}
    if not jevlib.api_key():
        entry["skipped"] = "no_key"
        jevlib.log(FEATURE, entry)
        return None
    existing = [candidates(f["content"], PER_FACT) for f in facts]
    state = {
        "new": {f"N{i}": jevlib.redact(f["content"], 400) for i, f in enumerate(facts)},
        "existing": {f"N{i}": ({f"E{j}": jevlib.redact(c, 300) for j, (_, c) in enumerate(ex)} or "(nothing similar)")
                     for i, ex in enumerate(existing)},
    }
    entry["called"] = True
    t0 = time.monotonic()
    try:
        a, usage = jevlib.ask(state, _questions(len(facts), existing), timeout=20.0)
    except jevlib.JevError as exc:
        entry["error"] = str(exc)
        jevlib.log(FEATURE, entry)
        return None
    verdicts = []
    for i, ex in enumerate(existing):
        lasting = jevlib.noul(a, f"lasting::{i}")
        same = [jevlib.noul(a, f"same::{i}::{j}") for j in range(len(ex))]
        repl = [jevlib.noul(a, f"replaces::{i}::{j}") for j in range(len(ex))]
        duplicate = any(s >= SAME_AT for s in same)
        keep = lasting >= KEEP_AT and not duplicate
        outdated = [ex[j][0] for j in range(len(ex)) if keep and repl[j] >= REPLACE_AT and same[j] < SAME_AT]
        verdicts.append({"mode": mode, "keep": keep, "duplicate": duplicate, "lasting": round(lasting, 3),
                         "outdated": outdated})
    entry.update({"latency_ms": round((time.monotonic() - t0) * 1000), "input_tokens": usage.get("input_tokens"),
                  "kept": sum(v["keep"] for v in verdicts), "duplicates": sum(v["duplicate"] for v in verdicts),
                  "outdated": sum(len(v["outdated"]) for v in verdicts),
                  "lasting": [v["lasting"] for v in verdicts]})
    jevlib.log(FEATURE, entry)
    return verdicts
