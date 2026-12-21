from types import SimpleNamespace

from nova.runcontext import REST, REST_COMPACTED, summarise


def run(id, session="s1", prompt="", **kw):
    base = dict(id=id, session_id=session, prompt=prompt, backend="claude", model="m", cost_usd=None,
                input_tokens=0, output_tokens=0, turns=0, tool_count=0,
                resume_at=None, parent_run_id=None if id == "a" else chr(ord(id) - 1))
    return SimpleNamespace(**{**base, **kw})


def ev(kind, **data):
    return {"kind": kind, "data": data}


def test_used_limit_and_totals():
    thread = [run("a", session="old", input_tokens=10, output_tokens=1, cost_usd=0.5, turns=2, tool_count=3),
              run("b", input_tokens=20, output_tokens=2, cost_usd=0.25, turns=1, tool_count=1),
              run("c", input_tokens=5, output_tokens=3)]
    events = {"a": [ev("usage", input=999, cache_read=4), ev("usage", limit=50)],
              "b": [ev("usage", input=100, cache_read=40, cache_write=10, output=1), ev("usage", limit=1000)],
              "c": [ev("usage", output=9)]}
    got = summarise(thread, events)
    assert got["used"] == 150 and got["limit"] == 1000 and got["model"] == "m" and got["backend"] == "claude"
    # input counts every recorded call with its cache reads and writes (a: 999+4, b: 100+40+10); c recorded none
    assert got["tokens"] == {"input": 1003 + 150 + 5, "output": 6, "cache_read": 44}
    assert (got["cost_usd"], got["messages"], got["turns"], got["steps"]) == (0.75, 3, 3, 4)


def test_tokens_in_hold_the_cache_reads_even_when_the_run_total_left_out_subagents():
    """Claude's end-of-run total missed its subagents' calls: 9.7M in, while the calls read 23.9M from cache."""
    thread = [run("a", input_tokens=10)]
    events = {"a": [ev("usage", input=5, cache_read=60, cache_write=5), ev("usage", input=1, cache_read=40)]}
    got = summarise(thread, events)["tokens"]
    assert got["cache_read"] == 100 and got["input"] == 111 and got["input"] >= got["cache_read"]


def test_nothing_known():
    got = summarise([run("a", session=None)], {})
    assert got["used"] is None and got["limit"] is None and got["cost_usd"] is None and got["parts"] == []


def test_session_is_the_trailing_runs_with_the_last_session_id():
    thread = [run("a", prompt="x" * 40), run("b", session="s2", prompt="y" * 8), run("c", session="s2", prompt="z" * 8)]
    assert summarise(thread, {})["parts"] == [{"label": "Your messages", "tokens": 4, "count": 2}]
    no_session = [run("a", prompt="x" * 40), run("b", session=None, prompt="y" * 8)]
    assert summarise(no_session, {})["parts"] == [{"label": "Your messages", "tokens": 2, "count": 1}]


def test_parts_order_merge_and_rest():
    events = [ev("text", text="w" * 40), ev("text", text="w" * 40, parent="p"),
              ev("tool_start", tool="Read", input="i" * 40), ev("tool_end", tool="Read", result="r" * 400, chars=4000),
              ev("tool_start", tool="Bash", input="i" * 8), ev("tool_end", tool="Bash", result="", parent="p")]
    for n in range(9):
        events.append(ev("tool_start", tool=f"T{n}", input="i" * (4 * (n + 1))))
    events.append(ev("usage", input=2000))
    got = summarise([run("a", prompt="p" * 80)], {"a": events})["parts"]
    labels = [p["label"] for p in got]
    assert labels[0] == "Read" and got[0] == {"label": "Read", "tokens": 1010, "count": 1}
    assert labels[-4:] == ["Other tools", "Agent's words", "Your messages", REST]
    assert got[-3] == {"label": "Agent's words", "tokens": 10, "count": 1}
    assert len(labels) == 8 + 1 + 3 and got[-2]["count"] == 1
    assert sum(p["tokens"] for p in got) == 2000 and got[-1]["count"] == 0


def test_only_what_came_after_the_last_compaction_is_counted():
    thread = [run("a", prompt="p" * 40), run("b", prompt="q" * 80), run("c", prompt="r" * 16)]
    events = {"a": [ev("text", text="x" * 400)],
              "b": [ev("text", text="y" * 400), ev("note", text="summarised", compact=True), ev("text", text="z" * 40),
                    ev("usage", input=1000)],
              "c": [ev("note", text="an ordinary note"), ev("text", text="w" * 8)]}
    got = summarise(thread, events)
    assert got["compactions"] == 1
    assert got["parts"] == [{"label": "Agent's words", "tokens": 12, "count": 2},
                            {"label": "Your messages", "tokens": 4, "count": 1},
                            {"label": REST_COMPACTED, "tokens": 984, "count": 0}]


def test_no_compaction_counts_everything():
    got = summarise([run("a", prompt="p" * 40)], {"a": [ev("text", text="x" * 400), ev("usage", input=500)]})
    assert got["compactions"] == 0 and got["limit_earlier"] is False
    assert [p["label"] for p in got["parts"]] == ["Agent's words", "Your messages", REST]


def test_used_is_stale_until_a_usage_event_follows_the_newest_compaction():
    thread = [run("a"), run("b")]
    before = ev("usage", input=900)
    note = ev("note", text="summarised", compact=True)
    assert summarise(thread, {"a": [before]})["used_stale"] is False
    assert summarise(thread, {"a": [before], "b": [note]})["used_stale"] is True
    assert summarise(thread, {"a": [before], "b": [note, ev("usage", limit=1000)]})["used_stale"] is True
    assert summarise(thread, {"a": [before], "b": [note, ev("usage", input=300)]})["used_stale"] is False
    assert summarise(thread, {"a": [note, before]})["used_stale"] is False


def test_runs_the_agent_no_longer_remembers_stay_in_the_totals_but_not_in_the_context():
    # a asked, b answered in s1; c went back to a (a copy of s1, now s2), so b is left behind
    thread = [run("a", prompt="x" * 8, input_tokens=1, cost_usd=0.5, turns=1),
              run("b", prompt="y" * 40, input_tokens=10, cost_usd=0.25, turns=1),
              run("c", session="s2", prompt="z" * 8, parent_run_id="a", resume_at="u", input_tokens=2, cost_usd=0.1)]
    events = {"a": [ev("usage", input=100)], "b": [ev("usage", input=900), ev("text", text="w" * 400)],
              "c": [ev("text", text="v" * 40)]}
    got = summarise(thread, events)
    assert got["went_back"] is True
    assert got["messages"] == 2 and got["used"] is None  # b's 900 is not the size of c's context
    assert got["parts"] == [{"label": "Agent's words", "tokens": 10, "count": 1}, {"label": "Your messages", "tokens": 4, "count": 2}]
    assert (got["tokens"]["input"], got["cost_usd"], got["turns"]) == (100 + 900 + 2, 0.85, 2)  # c recorded no call yet
    events["c"].append(ev("usage", input=150))
    assert summarise(thread, events)["used"] == 150 and summarise(thread, events)["went_back"] is False
    assert summarise([run("a")], {})["went_back"] is False  # a new conversation has no size yet either, but did not go back
