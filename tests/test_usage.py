import json
import time

import pytest

from nova.usage import estimate_cost, load_usage, parse_transcript, summarize


def line(mid, model="claude-haiku-5-5", ts="2026-11-17T10:00:00Z", session="s1", **usage):
    usage = {"input_tokens": 10, "output_tokens": 20, **usage}
    return json.dumps({"type": "assistant", "sessionId": session, "timestamp": ts,
                       "message": {"id": mid, "model": model, "usage": usage}})


@pytest.mark.parametrize("model,expected", [
    ("claude-opus-5-5-20261001", 4), ("claude-opus-5-1", 5), ("claude-fable-5-1", 10),
    ("claude-haiku-5-5", 0.5), ("claude-sonnet-5-5", 2),   # 1M input is a long prompt for Haiku 5.5
])
def test_price_prefixes(model, expected):
    assert estimate_cost(model, {"input": 1_000_000, "output": 0, "cacheRead": 0,
                                 "cacheWrite5m": 0, "cacheWrite1h": 0}) == pytest.approx(expected)


def test_unknown_model_is_unpriced():
    assert estimate_cost("gpt-x", {"input": 1, "output": 1, "cacheRead": 0, "cacheWrite5m": 0, "cacheWrite1h": 0}) is None


def test_haiku_long_prompt_and_cache_writes_and_fast():
    long = {"input": 50_000, "output": 0, "cacheRead": 60_000, "cacheWrite5m": 0, "cacheWrite1h": 0}
    assert estimate_cost("claude-haiku-5-5", long) == pytest.approx((50_000 * 0.5 + 60_000 * 0.05) / 1e6)
    writes = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite5m": 1_000_000, "cacheWrite1h": 1_000_000}
    assert estimate_cost("claude-sonnet-5", writes) == pytest.approx(2 * 1.25 + 2 * 2)
    one = {"input": 1_000_000, "output": 0, "cacheRead": 0, "cacheWrite5m": 0, "cacheWrite1h": 0}
    assert estimate_cost("claude-sonnet-5", one, fast=True) == pytest.approx(4)


def test_parse_dedupes_and_splits_cache_writes():
    text = "\n".join([
        line("m1", cache_creation_input_tokens=100),
        line("m1", cache_creation_input_tokens=100),                   # same message, another block
        line("m2", cache_creation={"ephemeral_5m_input_tokens": 3, "ephemeral_1h_input_tokens": 4}),
        "not json", json.dumps({"type": "user", "usage": {}}),
        line("m3", model="<synthetic>"),
        json.dumps({"type": "assistant", "message": {"id": "m4", "usage": {"input_tokens": 1}}}),  # no model
    ])
    records = parse_transcript(text, "fallback")
    assert [r["id"] for r in records] == ["m1", "m2"]
    assert records[0]["cacheWrite"] == 100 and records[1]["cacheWrite"] == 7
    assert records[0]["sessionId"] == "s1"


def test_load_usage_caches_and_filters(tmp_path):
    project = tmp_path / "-home-x"
    project.mkdir()
    (project / "a.jsonl").write_text(line("m1") + "\n" + line("m2", ts="2020-01-01T00:00:00Z"))
    since = time.time() - 365 * 86400
    first = load_usage(tmp_path, since)
    assert [r["id"] for r in first] == ["m1"]
    assert load_usage(tmp_path, since) == first


def test_summarize_periods_and_sources():
    now = time.mktime(time.strptime("2026-11-17 12:00", "%Y-%m-%d %H:%M"))
    def rec(mid, days_ago, session, model="claude-haiku-5-5"):
        return {"id": mid, "ts": now - days_ago * 86400, "model": model, "sessionId": session, "input": 1_000_000,
                "output": 0, "cacheRead": 0, "cacheWrite": 0, "cost": 0.1}
    records = [rec("a", 0, "nova-s"), rec("b", 3, "dash-s"), rec("c", 20, "me"), rec("d", 40, "me")]
    s = summarize(records, now, {"nova-s": "nova"})
    assert s["periods"]["today"]["totals"]["messages"] == 1
    assert s["periods"]["week"]["totals"]["messages"] == 2
    assert s["periods"]["month"]["totals"]["messages"] == 3
    month = s["periods"]["month"]["by_source"]
    assert (month["nova"]["messages"], month["interactive"]["messages"]) == (1, 2)
    assert len(s["daily"]) == 14 and s["daily"][-1]["cost"] == pytest.approx(0.1)
