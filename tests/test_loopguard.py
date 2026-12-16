from nova import loopguard
from nova.loopguard import Guard


def call(n, tool, arg, ok=True, result=""):
    """A tool's start and end events, as agentstream writes them (opencode writes both at the end too)."""
    return [{"seq": n * 2, "kind": "tool_start", "data": {"id": f"c{n}", "tool": tool, "arg": arg, "input": ""}},
            {"seq": n * 2 + 1, "kind": "tool_end", "data": {"id": f"c{n}", "tool": tool, "ok": ok, "result": result}}]


def feed(repeat, *calls):
    guard, hits = Guard(repeat), []
    for n, args in enumerate(calls):
        hits += guard.feed(call(n, *args))
    return hits


def fail(arg="make", result="boom"):
    return ("Bash", arg, False, result)


def test_same_failure_three_times():
    assert feed(3, fail(), fail(), fail()) == ["loop_fail"]


def test_the_same_failure_in_three_subagents_is_no_loop():
    guard = Guard(3)
    for n in range(3):
        events = call(n, *fail())
        for event in events:
            event["data"]["parent"] = f"a{n}"
        assert guard.feed(events) == []


def test_different_errors_do_not_count():
    assert feed(3, fail(result="a"), fail(result="b"), fail(result="a")) == []


def test_success_resets_the_streak():
    assert feed(3, fail(), fail(), ("Bash", "make", True, "ok"), fail()) == []


def test_failures_with_other_tools_between_still_count():
    other = ("Read", "a.py", True, "x")
    assert feed(3, fail(), other, fail(), other, fail()) == ["loop_fail"]


def test_poll_with_sleeps_between():
    poll, nap = ("Bash", "gh run view 1", True, "queued"), ("Bash", "sleep 30", True, "")
    assert feed(3, poll, nap, poll, nap, poll) == ["loop_poll"]


def test_poll_with_a_wait_tool():
    poll = ("Bash", "gh run view 1", True, "queued")
    assert feed(3, poll, ("mcp_wait", "", True, ""), poll, ("Sleep", "", True, ""), poll) == ["loop_poll"]


def test_poll_with_embedded_sleep():
    poll = ("Bash", "sleep 60; gh run view 1", True, "queued")
    assert feed(3, poll, poll, poll) == ["loop_poll"]


def test_other_tool_between_polls_resets():
    poll, nap = ("Bash", "gh run view 1", True, ""), ("Bash", "sleep 30", True, "")
    assert feed(3, poll, nap, poll, nap, ("Edit", "a.py", True, ""), poll, nap, poll) == []


def test_identical_calls_without_waits_are_no_poll():
    poll = ("Read", "a.py", True, "x")
    assert feed(3, poll, poll, poll, poll) == []


def test_off_when_repeat_is_zero():
    assert feed(0, fail(), fail(), fail(), fail()) == []


def test_each_kind_once():
    guard = Guard(2)
    assert guard.feed(call(0, "Bash", "x", False, "e") + call(1, "Bash", "x", False, "e")) == ["loop_fail"]
    assert guard.feed(call(2, "Bash", "x", False, "e")) == []


def test_chunks_give_the_same_result():
    events = [e for n in range(3) for e in call(n, "Bash", "make", False, "boom")]
    guard, hits = Guard(3), []
    for event in events:
        hits += guard.feed([event])
    assert hits == ["loop_fail"]


def test_a_bare_sleep_is_a_wait_and_a_command_after_it_is_not():
    assert loopguard.is_wait("Bash", "  sleep 30 ; ")
    assert not loopguard.is_wait("Bash", "sleep 30; gh run view")
    assert not loopguard.is_wait("Bash", "echo sleep 30")
