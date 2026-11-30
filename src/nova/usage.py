"""Claude Code usage from its transcripts: tokens and an estimated cost at API list prices.

Covers every Claude Code session on the machine, interactive or run by an agent.
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

# (prefix, input, output, cache read) in USD per million tokens; the longest prefix wins
PRICES: list[tuple[str, float, float, float]] = [
    ("claude-fable-5-1", 10, 50, 0.25),
    ("claude-mythos-5-1", 10, 50, 0.25),
    ("claude-fable-5", 10, 50, 1),
    ("claude-mythos-5", 10, 50, 1),
    ("claude-opus-5-5", 4, 20, 0.2),
    ("claude-opus-5", 5, 25, 0.5),
    ("claude-opus-4", 5, 25, 0.5),
    ("claude-sonnet-5", 2, 10, 0.2),
    ("claude-sonnet-4", 3, 15, 0.3),
    ("claude-haiku-5-5", 0.1, 0.5, 0.01),
    ("claude-haiku-4", 1, 5, 0.1),
]
HAIKU_55_LONG = (0.5, 2.5, 0.05)  # Haiku 5.5 bills prompts over 100K tokens at a higher rate
DAY = 86400
CHART_DAYS = 14

_cache: dict[str, tuple[str, list[dict]]] = {}


def _n(value: object) -> float:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def estimate_cost(model: str, u: dict, fast: bool = False) -> float | None:
    price = next(((i, o, c) for prefix, i, o, c in PRICES if model.startswith(prefix)), None)
    if price is None:
        return None
    if model.startswith("claude-haiku-5-5") and u["input"] + u["cacheRead"] + u["cacheWrite5m"] + u["cacheWrite1h"] > 100_000:
        price = HAIKU_55_LONG
    i, o, c = price
    cost = (u["input"] * i + u["output"] * o + u["cacheRead"] * c
            + u["cacheWrite5m"] * i * 1.25 + u["cacheWrite1h"] * i * 2) / 1_000_000
    return cost * 2 if fast else cost


def _ts(text: str) -> float | None:
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


def parse_transcript(text: str, fallback_session: str = "") -> list[dict]:
    """One record per API message: Claude Code writes one line per content block, so dedupe by id."""
    out: dict[str, dict] = {}
    for raw in text.split("\n"):
        if '"usage"' not in raw:
            continue
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(e, dict) or e.get("type") != "assistant":
            continue
        m = e.get("message") or {}
        u = m.get("usage") if isinstance(m, dict) else None
        model = m.get("model") if isinstance(m, dict) else None
        if not u or not isinstance(model, str) or not model or model.startswith("<"):
            continue
        mid = str(m.get("id") or e.get("uuid") or "")
        ts = _ts(str(e.get("timestamp") or ""))
        if not mid or ts is None:
            continue
        split = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else None
        cw1h = _n(split.get("ephemeral_1h_input_tokens")) if split else 0
        cw5m = _n(split.get("ephemeral_5m_input_tokens")) if split else _n(u.get("cache_creation_input_tokens"))
        tokens = {"input": _n(u.get("input_tokens")), "output": _n(u.get("output_tokens")),
                  "cacheRead": _n(u.get("cache_read_input_tokens")), "cacheWrite5m": cw5m, "cacheWrite1h": cw1h}
        out[mid] = {"id": mid, "ts": ts, "model": model,
                    "sessionId": e["sessionId"] if isinstance(e.get("sessionId"), str) else fallback_session,
                    "input": tokens["input"], "output": tokens["output"], "cacheRead": tokens["cacheRead"],
                    "cacheWrite": cw5m + cw1h, "cost": estimate_cost(model, tokens, u.get("speed") == "fast")}
    return list(out.values())


def load_usage(projects_dir: Path, since: float) -> list[dict]:
    """Every record newer than `since`; files are re-read only when their size or mtime changed."""
    by_id: dict[str, dict] = {}
    seen: set[str] = set()
    for path in projects_dir.glob("*/*.jsonl") if projects_dir.is_dir() else []:
        try:
            st = path.stat()
        except OSError:
            continue
        if st.st_mtime < since:
            continue
        key = f"{st.st_size}:{st.st_mtime_ns}"
        seen.add(str(path))
        cached = _cache.get(str(path))
        if cached is None or cached[0] != key:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            cached = (key, parse_transcript(text, path.stem))
            _cache[str(path)] = cached
        for record in cached[1]:
            if record["ts"] >= since:
                by_id[record["id"]] = record
    for stale in set(_cache) - seen:
        _cache.pop(stale, None)
    return list(by_id.values())


def _totals() -> dict:
    return {"cost": 0.0, "input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "messages": 0, "unpriced": 0}


def _add(t: dict, r: dict) -> None:
    for key in ("input", "output", "cacheRead", "cacheWrite"):
        t[key] += r[key]
    t["messages"] += 1
    if r["cost"] is None:
        t["unpriced"] += 1
    else:
        t["cost"] += r["cost"]


def _tokens(r: dict) -> float:
    return r["input"] + r["output"] + r["cacheRead"] + r["cacheWrite"]


def _period(records: list[dict], sources: dict[str, str]) -> dict:
    totals = _totals()
    by_source = {"nova": _totals(), "interactive": _totals()}
    models: dict[str, dict] = {}
    for r in records:
        _add(totals, r)
        _add(by_source[sources.get(r["sessionId"], "interactive")], r)
        m = models.setdefault(r["model"], {"model": r["model"], "cost": 0.0, "tokens": 0, "messages": 0})
        m["cost"] += r["cost"] or 0
        m["tokens"] += _tokens(r)
        m["messages"] += 1
    return {"totals": totals, "by_source": by_source,
            "by_model": sorted(models.values(), key=lambda m: (-m["cost"], -m["tokens"]))}


def summarize(records: list[dict], now: float, sources: dict[str, str]) -> dict:
    """Today / 7 days / 30 days, and cost per day for the chart (local calendar days)."""
    today_start = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
    days = [time.strftime("%Y-%m-%d", time.localtime(now - i * DAY)) for i in range(CHART_DAYS - 1, -1, -1)]
    daily = {d: {"day": d, "cost": 0.0, "tokens": 0} for d in days}
    for r in records:
        day = time.strftime("%Y-%m-%d", time.localtime(r["ts"]))
        if day in daily:
            daily[day]["cost"] += r["cost"] or 0
            daily[day]["tokens"] += _tokens(r)
    return {
        "daily": list(daily.values()),
        "periods": {
            "today": _period([r for r in records if r["ts"] >= today_start], sources),
            "week": _period([r for r in records if r["ts"] >= now - 7 * DAY], sources),
            "month": _period([r for r in records if r["ts"] >= now - 30 * DAY], sources),
        },
    }
