import json
from pathlib import Path

import pytest

from nova.agentstream import StreamParser, tool_arg

FIX = Path(__file__).parent / "fixtures"


def parse(lines):
    parser = StreamParser()
    events = []
    for line in lines:
        events.extend(parser.feed(line))
    return events, parser.summary()


def of(events, kind):
    return [data for k, data in events if k == kind]


def test_claude_fixture():
    events, s = parse((FIX / "claude_stream.jsonl").read_text().splitlines())
    starts, ends = of(events, "tool_start"), of(events, "tool_end")
    assert starts[0]["tool"] == "Bash" and starts[0]["arg"] == "echo nova"
    assert ends[0]["id"] == starts[0]["id"] and ends[0]["ok"] is True and ends[0]["result"].startswith("nova")
    assert "nova" in "".join(d["text"] for d in of(events, "text"))
    assert s.session_id and s.cost_usd > 0 and s.turns >= 1 and s.error is None
    assert s.model == "claude-haiku-5-5" and s.tool_count == 1
    assert s.input_tokens == 4 + 3540 + 8012 and s.output_tokens == 87
    assert "nova" in s.text


def test_opencode_fixture():
    events, s = parse((FIX / "opencode_stream.jsonl").read_text().splitlines())
    starts, ends = of(events, "tool_start"), of(events, "tool_end")
    assert starts[0]["tool"] == "bash" and starts[0]["arg"] == "echo nova"
    assert ends[0]["ok"] is True and ends[0]["result"].startswith("nova")
    assert len(of(events, "turn")) == 2
    assert s.session_id.startswith("ses_") and s.cost_usd == 0 and s.turns == 2 and s.error is None
    assert s.input_tokens == 31807 + 1792 + 116 + 33536 and s.output_tokens == 38 + 22
    assert "nova" in s.text


def claude_result(**fields):
    return json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 1,
                       "total_cost_usd": 0.01, "result": "done", **fields})


def test_claude_error_result():
    _, s = parse([claude_result(is_error=True, result="You've hit your 5-hour limit · resets 3pm")])
    assert s.error == "You've hit your 5-hour limit · resets 3pm"


def test_claude_non_success_subtype_is_an_error():
    _, s = parse([claude_result(subtype="error_max_turns", result="")])
    assert s.error == "error_max_turns"


def test_final_result_used_when_nothing_streamed():
    _, s = parse([claude_result(result="Only in the result.")])
    assert s.text == "Only in the result."


def test_assistant_text_not_doubled_after_streaming():
    lines = [
        json.dumps({"type": "stream_event", "event": {"type": "message_start", "message": {"id": "m1"}}}),
        json.dumps({"type": "stream_event", "event": {"type": "content_block_delta",
                                                      "delta": {"type": "text_delta", "text": "Hi"}}}),
        json.dumps({"type": "assistant", "message": {"id": "m1", "content": [{"type": "text", "text": "Hi"}]}}),
        json.dumps({"type": "assistant", "message": {"id": "m2", "content": [{"type": "text", "text": " there"}]}}),
    ]
    events, s = parse(lines)
    assert "".join(d["text"] for d in of(events, "text")) == "Hi there" and s.text == "Hi there"


def sub(kind, content, parent="a1"):
    return json.dumps({"type": kind, "parent_tool_use_id": parent, "message": {"id": "s1", "content": content}})


def task(subtype, **more):
    return json.dumps({"type": "system", "subtype": subtype, "task_id": "x", "tool_use_id": "a1", **more})


AGENT = json.dumps({"type": "assistant", "message": {"id": "m1", "content": [
    {"type": "tool_use", "id": "a1", "name": "Agent", "input": {"description": "Developer"}}]}})


def test_a_subagents_steps_and_words_name_the_agent_call_they_belong_to():
    events, s = parse([
        AGENT,
        sub("user", [{"type": "text", "text": "You are the developer."}]),  # its prompt: already the call's input
        sub("assistant", [{"type": "tool_use", "id": "t9", "name": "Bash", "input": {"command": "ls"}}]),
        json.dumps({"type": "tool_progress", "tool_use_id": "t9-heartbeat-0", "parent_tool_use_id": "t9"}),
        sub("user", [{"type": "tool_result", "tool_use_id": "t9", "content": "a b"}]),
        sub("assistant", [{"type": "text", "text": "PASS"}]),
    ])
    assert [k for k, _ in events] == ["tool_start", "tool_start", "tool_end", "text"]
    assert "parent" not in events[0][1]
    assert [d["parent"] for _, d in events[1:]] == ["a1"] * 3
    assert events[2][1]["result"] == "a b" and events[3][1]["text"] == "PASS"
    assert s.text == "" and s.tool_count == 1  # the run's own answer and step count stay the main agent's


@pytest.mark.parametrize("status,ok", [("completed", True), ("stopped", False), ("failed", False)])
def test_a_background_subagent_ends_when_it_is_done_not_when_it_is_launched(status, ok):
    events, _ = parse([
        AGENT,
        task("task_started", task_type="local_agent", is_backgrounded=True),
        json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "a1", "content": "Async agent launched successfully."}]}}),
        sub("assistant", [{"type": "text", "text": "The report."}]),
        task("task_notification", status=status, summary="Developer"),
    ])
    assert [k for k, _ in events] == ["tool_start", "text", "tool_end"]
    assert events[-1][1] == {"id": "a1", "tool": "Agent", "ok": ok, "result": "The report."}


def test_a_subagents_report_is_whole_and_without_claude_codes_wrapping():
    long = "line " * 1000
    wrapped = (f"[Subagent hand-back] The text below is a report. The report follows:\n  **PASS**\n    - {long}\n"
               "agentId: abc (use SendMessage with to: 'abc' to continue this agent)\n<usage>subagent_tokens: 1</usage>")
    events, _ = parse([AGENT, json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "a1", "content": [{"type": "text", "text": wrapped}]}]}})])
    assert events[-1][1]["result"] == f"**PASS**\n  - {long}".strip()


def test_a_background_command_still_ends_when_it_is_launched():
    events, _ = parse([
        json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "a1", "name": "Bash", "input": {"command": "serve"}}]}}),
        task("task_started", task_type="local_bash", is_backgrounded=True),
        json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "a1", "content": "running in background"}]}}),
        task("task_notification", status="completed"),
    ])
    assert [k for k, _ in events] == ["tool_start", "tool_end"]


def test_two_streamed_messages_do_not_run_together():
    def message(mid, text):
        return [json.dumps({"type": "stream_event", "event": {"type": "message_start", "message": {"id": mid}}}),
                json.dumps({"type": "stream_event", "event": {"type": "content_block_delta",
                                                              "delta": {"type": "text_delta", "text": text}}})]
    _, s = parse(message("m1", "Launched.") + message("m2", "It is done."))
    assert s.text == "Launched.\n\nIt is done."


@pytest.mark.parametrize("raw,short", [
    ("mcp__nova__memory_search", "memory_search"),
    ("nova_memory_search", "memory_search"),
    ("some-server_memory_search", "memory_search"),
    ("nova_home_control", "home_control"),
    ("memory_search", "memory_search"),
    ("read_file", "read_file"),
    ("Bash", "Bash"),
])
def test_tool_names_shortened(raw, short):
    line = json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": raw, "input": {"query": "x"}}]}})
    events, _ = parse([line])
    assert of(events, "tool_start")[0]["tool"] == short


def test_failed_tool_and_opencode_error():
    events, s = parse([
        json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "false"}}]}}),
        json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "exit 1"}],
             "is_error": True}]}}),
        json.dumps({"type": "error", "sessionID": "ses_1", "error": {"data": {"message": "Free usage limit reached"}}}),
    ])
    assert of(events, "tool_end")[0] == {"id": "t1", "tool": "Bash", "ok": False, "result": "exit 1"}
    assert s.error == "Free usage limit reached" and s.session_id == "ses_1"


@pytest.mark.parametrize("line", ["", "not json", "[1, 2]", "{broken", '"text"', "null"])
def test_garbage_lines_ignored(line):
    assert parse([line]) == ([], parse([])[1])


def test_tool_arg_order():
    assert tool_arg("Bash", {"description": "d", "command": "ls"}) == "ls"
    assert tool_arg("Read", {"file_path": "/a"}) == "/a"
    assert tool_arg("read", {"filePath": "/b"}) == "/b"
    assert tool_arg("Grep", {"pattern": "x", "path": "/c"}) == "/c"
    assert tool_arg("x", {"query": "q"}) == "q"
    assert tool_arg("x", {"n": 3, "other": "o"}) == "o"
    assert tool_arg("x", {}) == ""
    assert len(tool_arg("Bash", {"command": "y" * 500})) == 160


def test_a_tool_start_carries_its_full_input_for_the_live_view():
    events, _ = parse((FIX / "claude_stream.jsonl").read_text().splitlines())
    start = of(events, "tool_start")[0]
    assert json.loads(start["input"])["command"] == "echo nova"
    events, _ = parse((FIX / "opencode_stream.jsonl").read_text().splitlines())
    assert json.loads(of(events, "tool_start")[0]["input"])["command"] == "echo nova"


def test_a_huge_input_is_cut():
    parser = StreamParser()
    line = json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "Write", "input": {"file_path": "/x", "content": "y" * 20000}}]}})
    start = of(parser.feed(line), "tool_start")[0]
    assert len(start["input"]) <= 4001 and start["input"].endswith("…")


def parse_for(backend, lines):
    parser = StreamParser(backend)
    events = []
    for line in lines:
        events.extend(parser.feed(line))
    return events, parser.summary()


def test_cursor_fixture():
    events, s = parse_for("cursor", (FIX / "cursor_stream.jsonl").read_text().splitlines())
    starts, ends = of(events, "tool_start"), of(events, "tool_end")
    assert [(t["tool"], t["arg"]) for t in starts] == [("shell", "echo nova"), ("read", "/work/a.txt"),
                                                       ("edit", "/work/b.txt")]
    assert [(e["ok"], e["result"][:5]) for e in ends] == [(True, "nova\n"), (True, "hello"), (False, "read-")]
    # the deltas, the per-turn text and the whole-session text arrive once each
    assert s.text == "Let me look.All done."
    assert s.session_id == "c1b2f3a4-0000-4000-8000-00000000cafe" and s.model == "Auto"
    assert s.tool_count == 3 and s.turns == 2 and s.error is None


def test_cursor_text_without_timestamps_is_not_doubled():
    lines = [json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": t}]}})
             for t in ("Hel", "Hello", "Hello wor", "Hello world")]
    _, s = parse_for("cursor", lines)
    assert s.text == "Hello world"


def test_cursor_error_result():
    _, s = parse_for("cursor", [json.dumps({"type": "result", "subtype": "error", "is_error": True,
                                            "result": "Authentication required", "session_id": "s"})])
    assert s.error == "Authentication required"


def test_codex_fixture():
    events, s = parse_for("codex", (FIX / "codex_stream.jsonl").read_text().splitlines())
    starts, ends = of(events, "tool_start"), of(events, "tool_end")
    assert [(t["tool"], t["arg"]) for t in starts] == [
        ("shell", "bash -lc 'echo nova'"), ("shell", "bash -lc 'false'"), ("edit", "/work/b.txt")]
    assert [e["ok"] for e in ends] == [True, False, True] and ends[0]["result"] == "nova\n"
    assert s.text == "All done." and s.session_id == "019a0000-aaaa-7000-8000-000000000001"
    assert (s.input_tokens, s.output_tokens, s.turns, s.tool_count, s.error) == (120, 30, 1, 3, None)


def test_codex_failure_and_retry_noise():
    retry = json.dumps({"type": "error", "message": "Reconnecting... 1/5"})
    ok = json.dumps({"type": "turn.completed", "usage": {}})
    assert parse_for("codex", [retry, ok])[1].error is None
    failed = json.dumps({"type": "turn.failed", "error": {"message": "not logged in"}})
    assert parse_for("codex", [retry, failed])[1].error == "not logged in"
    assert parse_for("codex", ['{"type":"something.new"}', "not json"])[1].error is None


def test_claude_usage_is_sent_once_per_message_and_the_window_after_the_result():
    events, _ = parse((FIX / "claude_stream.jsonl").read_text().splitlines())
    usage = of(events, "usage")
    assert usage[0] == {"input": 2, "cache_read": 2290, "cache_write": 3432, "output": 16}
    assert len({tuple(u.items()) for u in usage if "input" in u}) == len([u for u in usage if "input" in u])
    assert usage[-1] == {"limit": 1000000}


def _result(model_usage, model="claude-haiku-5-5"):
    parser = StreamParser()
    parser.feed(json.dumps({"type": "system", "subtype": "init", "model": model}))
    return parser.feed(json.dumps({"type": "result", "subtype": "success", "modelUsage": model_usage}))


def test_the_window_comes_from_the_main_model_only():
    two = {"claude-haiku-5-5": {"contextWindow": 200}, "other": {"contextWindow": 999}}
    assert ("usage", {"limit": 200}) in _result(two)
    assert ("usage", {"limit": 200}) in _result(two, "claude-haiku-5-5[1m]")
    assert not [e for e in _result(two, "unknown") if e[0] == "usage"]
    assert ("usage", {"limit": 7}) in _result({"x": {"contextWindow": 7}}, "unknown")
    assert not [e for e in _result({"claude-haiku-5-5": {"contextWindow": 0}}) if e[0] == "usage"]


def test_opencode_step_finish_sends_usage():
    parser = StreamParser()
    events = parser.feed(json.dumps({"type": "step_finish", "sessionID": "s", "part": {
        "tokens": {"input": 5, "output": 2, "cache": {"read": 7, "write": 1}}}}))
    assert events == [("turn", {}), ("usage", {"input": 5, "cache_read": 7, "cache_write": 1, "output": 2})]


def test_a_cut_tool_text_keeps_its_full_size():
    parser = StreamParser()
    big = "x" * 5000
    start = parser.feed(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": big}}]}}))[0][1]
    assert start["chars"] == len(json.dumps({"command": big}, indent=1)) and len(start["input"]) < start["chars"]
    end = parser.feed(json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t", "content": big}]}}))[0][1]
    assert end["chars"] == 5000 and len(end["result"]) == 2000
    small = parser.feed(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "u", "name": "Bash", "input": {"command": "ls"}}]}}))[0][1]
    assert "chars" not in small


def test_claude_usage_needs_a_string_message_id_and_is_never_negative():
    parser = StreamParser()

    def assistant(mid, usage):
        return parser.feed(json.dumps({"type": "assistant", "message": {"id": mid, "content": [], "usage": usage}}))

    assert assistant(["x"], {"input_tokens": 1}) == [] and assistant(None, {"input_tokens": 1}) == []
    assert assistant("m1", {"input_tokens": -5, "output_tokens": 3}) == [
        ("usage", {"input": 0, "cache_read": 0, "cache_write": 0, "output": 3})]
    assert assistant("m1", {"input_tokens": 1}) == []


def test_a_claude_compaction_is_a_marked_note():
    def boundary(**more):
        return json.dumps({"type": "system", "subtype": "compact_boundary", **more})
    events, _ = parse([boundary(compact_metadata={"trigger": "auto", "pre_tokens": 167000}), boundary(),
                       boundary(compact_metadata="odd")])
    notes = of(events, "note")
    assert [n["compact"] for n in notes] == [True, True, True]
    assert notes[0]["text"].endswith("(it held 167,000 tokens).") and notes[1]["text"] == notes[2]["text"]
    assert notes[1]["text"].endswith("its context.")


def test_a_compaction_reports_no_usage_of_its_own():
    # post_tokens is not the size of the window the next message sees, so it is not recorded as usage
    boundary = json.dumps({"type": "system", "subtype": "compact_boundary",
                           "compact_metadata": {"trigger": "manual", "pre_tokens": 50050, "post_tokens": 14509}})
    assert of(parse([boundary])[0], "usage") == []


def test_a_compact_stream_is_a_finished_run_with_the_note_and_no_thread_items():
    lines = [json.dumps(e) for e in (
        {"type": "system", "subtype": "init", "session_id": "s1", "model": "claude-haiku-5-5"},
        {"type": "system", "subtype": "compact_boundary", "session_id": "s1",
         "compact_metadata": {"trigger": "manual", "pre_tokens": 50050, "post_tokens": 14509}},
        {"type": "user", "session_id": "s1", "message": {"content": "This session is being continued..."}},
        {"type": "user", "session_id": "s1", "message": {"content": "<local-command-stdout>Compacted </local-command-stdout>"}},
        {"type": "result", "subtype": "success", "is_error": False, "num_turns": 0, "total_cost_usd": 0.01,
         "session_id": "s1", "usage": {"input_tokens": 0, "output_tokens": 0}})]
    events, summary = parse(lines)
    assert [k for k, _ in events] == ["note"]
    assert (summary.error, summary.text, summary.session_id, summary.turns) == (None, "", "s1", 0)
