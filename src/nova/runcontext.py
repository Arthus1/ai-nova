"""The Context panel's numbers for one conversation: how full the agent's context is and what filled it."""

from __future__ import annotations

from nova.runs import Run

CHARS_PER_TOKEN = 4
TOP_TOOLS = 8
REST = "System prompt, tool definitions and the rest"


def _session(thread: list[Run]) -> list[Run]:
    """The trailing runs that share the last run's agent session (just the last run without one)."""
    last = thread[-1]
    if not last.session_id:
        return [last]
    run = len(thread)
    while run > 1 and thread[run - 2].session_id == last.session_id:
        run -= 1
    return thread[run - 1:]


def _newest(runs: list[Run], events: dict[str, list[dict]], key: str) -> dict | None:
    for run in reversed(runs):
        for event in reversed(events.get(run.id, [])):
            if event["kind"] == "usage" and key in event["data"]:
                return event["data"]
    return None


def _parts(session: list[Run], events: dict[str, list[dict]], used: int | None) -> list[dict]:
    words = count = 0
    tools: dict[str, list[int]] = {}  # tool -> [characters, calls]
    for run in session:
        for event in events.get(run.id, []):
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
    parts.append({"label": "Your messages", "tokens": sum(len(r.prompt) for r in session) // CHARS_PER_TOKEN,
                  "count": len(session)})
    known = sum(p["tokens"] for p in parts)
    if used is not None and used > known:
        parts.append({"label": REST, "tokens": used - known, "count": 0})
    return [p for p in parts if p["tokens"] > 0]


def summarise(thread: list[Run], events: dict[str, list[dict]]) -> dict:
    """What the Context panel shows for a conversation (`thread` oldest first, `events` per run id)."""
    last = thread[-1]
    session = _session(thread)
    call = _newest(session, events, "input")
    used = call["input"] + call.get("cache_read", 0) + call.get("cache_write", 0) if call else None
    window = _newest(session, events, "limit")
    costs = [r.cost_usd for r in thread if r.cost_usd is not None]
    return {
        "backend": last.backend, "model": last.model, "used": used,
        "limit": window["limit"] if window else None,
        "tokens": {"input": sum(r.input_tokens for r in thread), "output": sum(r.output_tokens for r in thread),
                   "cache_read": sum(e["data"].get("cache_read", 0) for r in thread for e in events.get(r.id, [])
                                     if e["kind"] == "usage")},
        "cost_usd": sum(costs) if costs else None,
        "messages": len(thread), "turns": sum(r.turns for r in thread), "steps": sum(r.tool_count for r in thread),
        "parts": _parts(session, events, used),
    }
