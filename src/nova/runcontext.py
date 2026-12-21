"""The Context panel's numbers for one conversation: how full the agent's context is and what filled it."""

from __future__ import annotations

from nova.runs import Run, path

CHARS_PER_TOKEN = 4
TOP_TOOLS = 8
REST = "System prompt, tool definitions and the rest"
REST_COMPACTED = "Summary of the earlier conversation, system prompt and the rest"


def _session(thread: list[Run]) -> list[Run]:
    """The trailing runs that share the last run's agent session (just the last run without one). A run that
    went back (`resume_at`) runs in a copy of its parent's session: the runs before it count as its own."""
    last = thread[-1]
    if not last.session_id:
        return [last]
    run = len(thread)
    while run > 1 and (thread[run - 2].session_id == thread[run - 1].session_id or thread[run - 1].resume_at):
        run -= 1
    return thread[run - 1:]


def _newest(runs: list[Run], events: dict[str, list[dict]], key: str) -> dict | None:
    for run in reversed(runs):
        for event in reversed(events.get(run.id, [])):
            if event["kind"] == "usage" and key in event["data"]:
                return event["data"]
    return None


def _stale(runs: list[Run], events: dict[str, list[dict]]) -> bool:
    """True when the session's newest compaction came after its newest measure of the context size."""
    stale = False
    for run in runs:
        for event in events.get(run.id, []):
            if event["kind"] == "note" and event["data"].get("compact"):
                stale = True
            elif event["kind"] == "usage" and "input" in event["data"]:
                stale = False
    return stale


def _since_compaction(session: list[Run], events: dict[str, list[dict]]) -> tuple[list[tuple[Run, list[dict]]], int]:
    """Each run of the session with the events still in the context: what came before the agent's last
    compaction is gone from it (that run's own message too). Also how many compactions there were."""
    kept: list[tuple[Run, list[dict]]] = []
    count = 0
    for run in session:
        mine = events.get(run.id, [])
        marks = [i for i, e in enumerate(mine) if e["kind"] == "note" and e["data"].get("compact")]
        if marks:
            count += len(marks)
            kept = [(run, mine[marks[-1] + 1:])]
        else:
            kept.append((run, mine))
    return kept, count


def _parts(kept: list[tuple[Run, list[dict]]], compacted: bool, used: int | None) -> list[dict]:
    words = count = 0
    tools: dict[str, list[int]] = {}  # tool -> [characters, calls]
    for _, mine in kept:
        for event in mine:
            data = event["data"]
            if data.get("parent"):  # a sub-agent's own steps never enter the main context
                continue
            if event["kind"] == "text":
                words += len(data.get("text") or "")
                count += 1
            elif event["kind"] in ("tool_start", "tool_end"):
                start = event["kind"] == "tool_start"
                size = tools.setdefault(str(data.get("tool") or "tool"), [0, 0])
                size[0] += data.get("chars") or len(data.get("input" if start else "result") or "")
                size[1] += start
    ranked = sorted(tools.items(), key=lambda t: -t[1][0])
    parts = [{"label": name, "tokens": size[0] // CHARS_PER_TOKEN, "count": size[1]} for name, size in ranked[:TOP_TOOLS]]
    other = ranked[TOP_TOOLS:]
    if other:
        parts.append({"label": "Other tools", "tokens": sum(s[0] for _, s in other) // CHARS_PER_TOKEN,
                      "count": sum(s[1] for _, s in other)})
    parts.append({"label": "Agent's words", "tokens": words // CHARS_PER_TOKEN, "count": count})
    asked = [run for run, _ in kept[1 if compacted else 0:]]  # the compacting run's message is in the summary
    parts.append({"label": "Your messages", "tokens": sum(len(r.prompt) for r in asked) // CHARS_PER_TOKEN,
                  "count": len(asked)})
    known = sum(p["tokens"] for p in parts)
    if used is not None and used > known:
        parts.append({"label": REST_COMPACTED if compacted else REST, "tokens": used - known, "count": 0})
    return [p for p in parts if p["tokens"] > 0]


def _tokens_in(run, events: list[dict]) -> int:
    """A run's input tokens, cache reads and writes included, from the same model calls the cache reads are summed
    from. Claude's own total at the end of a run leaves out its subagents' calls, so it can be far smaller than
    the cache reads alone; it is only the fallback for a run that recorded no calls."""
    calls = [e["data"] for e in events if e["kind"] == "usage" and "input" in e["data"]]
    if not calls:
        return run.input_tokens
    return sum(c["input"] + c.get("cache_read", 0) + c.get("cache_write", 0) for c in calls)


def summarise(thread: list[Run], events: dict[str, list[dict]]) -> dict:
    """What the Context panel shows for a conversation (`thread` oldest first, `events` per run id). The
    size and the parts are the agent's context: only the runs it remembers. The totals are every run's."""
    last = thread[-1]
    session_path = path(thread)
    session = _session(session_path)
    # a run that went back has a new, shorter context: what an older run measured is not its size, so the
    # size stays unknown until the run reports its own
    forks = [i for i, r in enumerate(session) if r.resume_at]
    measured = session[forks[-1]:] if forks else session
    call = _newest(measured, events, "input")
    used = call["input"] + call.get("cache_read", 0) + call.get("cache_write", 0) if call else None
    window = _newest(session, events, "limit")
    kept, compactions = _since_compaction(session, events)
    costs = [r.cost_usd for r in thread if r.cost_usd is not None]
    return {
        "backend": last.backend, "model": last.model, "used": used,
        "limit": window["limit"] if window else None, "limit_earlier": False,
        "used_stale": _stale(measured, events),
        "went_back": used is None and bool(forks),  # the size is unknown because the conversation went back
        "tokens": {"input": sum(_tokens_in(r, events.get(r.id, [])) for r in thread),
                   "output": sum(r.output_tokens for r in thread),
                   "cache_read": sum(e["data"].get("cache_read", 0) for r in thread for e in events.get(r.id, [])
                                     if e["kind"] == "usage")},
        "cost_usd": sum(costs) if costs else None,
        "messages": len(session_path), "turns": sum(r.turns for r in thread), "steps": sum(r.tool_count for r in thread),
        "compactions": compactions, "parts": _parts(kept, compactions > 0, used),
    }
