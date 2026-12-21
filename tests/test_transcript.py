import json

from nova.transcript import FULL_CHARS, ITEM_CHARS, MAX_ITEMS, find_session, last_answer, read_item, read_items


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows) + "\n")
    return path


def msg(role, content, **extra):
    return {"type": role, "message": {"role": role, "content": content}, **extra}


def test_items_per_block(tmp_path):
    path = write(tmp_path / "s.jsonl", [
        msg("user", "hello"),
        msg("assistant", [{"type": "thinking", "thinking": ""}, {"type": "thinking", "thinking": "hmm"},
                          {"type": "tool_use", "id": "t1", "name": "Read", "input": {"file": "a b"}}]),
        msg("user", [{"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "x"}, {"type": "image"}]},
                     {"type": "tool_result", "tool_use_id": "gone", "content": "y"}, {"type": "image"}], isMeta=True),
    ])
    items, chars, earlier, compactions = read_items(path)
    assert (compactions, earlier) == (0, 0)
    assert [(i["n"], i["role"], i["kind"], i["tool"], i["text"]) for i in items] == [
        (0, "user", "text", None, "hello"),
        (1, "assistant", "thinking", None, "hmm"),
        (2, "assistant", "tool_use", "Read", '{"file":"a b"}'),
        (3, "user", "tool_result", "Read", "x\n[image]"),
        (4, "user", "tool_result", None, "y"),
        (5, "user", "image", None, "[image]"),
    ]
    assert items[0]["chars"] == 5 and items[0]["cut"] is False


def test_compaction_resets_and_sidechain_and_bad_lines_are_skipped(tmp_path):
    path = write(tmp_path / "s.jsonl", [
        msg("user", "old"),
        "not json", "[1]", {"type": "queue-operation"},
        {"type": "system", "subtype": "compact_boundary"},
        msg("user", "the summary", isCompactSummary=True),
        msg("assistant", "side", isSidechain=True),
        msg("assistant", "new"),
    ])
    items, _, _, compactions = read_items(path)
    assert compactions == 1
    assert [(i["n"], i["kind"], i["text"]) for i in items] == [(0, "summary", "the summary"), (1, "text", "new")]


def test_tool_name_is_forgotten_at_compaction(tmp_path):
    path = write(tmp_path / "s.jsonl", [
        msg("assistant", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}]),
        {"type": "system", "subtype": "compact_boundary"},
        msg("user", [{"type": "tool_result", "tool_use_id": "t1", "content": "r"}]),
    ])
    assert read_items(path)[0][0]["tool"] is None


def test_cut_and_full(tmp_path):
    big = "a" * (ITEM_CHARS + 10)
    huge = "b" * (FULL_CHARS + 5)
    path = write(tmp_path / "s.jsonl", [msg("user", "small"), msg("assistant", big), msg("user", huge)])
    items = read_items(path)[0]
    assert (len(items[1]["text"]), items[1]["chars"], items[1]["cut"]) == (ITEM_CHARS, ITEM_CHARS + 10, True)
    assert read_item(path, 1)[0] == {"n": 1, "text": big, "chars": ITEM_CHARS + 10, "cut": False}
    last = read_item(path, 2)[0]
    assert (len(last["text"]), last["chars"], last["cut"]) == (FULL_CHARS, FULL_CHARS + 5, True)
    assert read_item(path, 3)[0] is None and read_item(path, -1)[0] is None


def test_full_item_counts_after_compaction(tmp_path):
    path = write(tmp_path / "s.jsonl", [msg("user", "gone"), msg("user", "gone too"),
                                        {"type": "system", "subtype": "compact_boundary"}, msg("user", "kept")])
    assert read_item(path, 0)[0]["text"] == "kept" and read_item(path, 1)[0] is None
    assert read_item(path, 0)[1] == 1


def test_find_session(tmp_path):
    projects = tmp_path / "projects"
    older = write(projects / "a" / "abc.jsonl", [msg("user", "x")])
    newer = write(projects / "b" / "abc.jsonl", [msg("user", "x")])
    older.touch()
    newer.touch()
    assert find_session(projects, "abc") == newer
    assert find_session(projects, "nope") is None
    assert find_session(projects, "ses_abc") is None  # opencode
    for bad in ("", None, "../abc", "*", "a/b", "-x"):
        assert find_session(projects, bad) is None
    assert find_session(tmp_path / "missing", "abc") is None


def test_symlink_leaving_the_folder_is_not_followed(tmp_path):
    outside = write(tmp_path / "outside" / "evil.jsonl", [msg("user", "secret")])
    folder = tmp_path / "projects" / "a"
    folder.mkdir(parents=True)
    (folder / "evil.jsonl").symlink_to(outside)
    assert find_session(tmp_path / "projects", "evil") is None


def test_only_the_newest_items_are_listed(tmp_path):
    rows = [msg("user", f"m{i}") for i in range(MAX_ITEMS + 5)]
    path = write(tmp_path / "s.jsonl", rows)
    items, chars, earlier, _ = read_items(path)
    assert len(items) == MAX_ITEMS and earlier == 5
    assert (items[0]["n"], items[-1]["n"], items[0]["text"]) == (5, MAX_ITEMS + 4, "m5")
    assert chars == sum(len(f"m{i}") for i in range(MAX_ITEMS + 5))
    assert read_item(path, 0)[0]["text"] == "m0"  # an unlisted one can still be read


def test_odd_blocks_and_a_half_written_last_line(tmp_path):
    path = write(tmp_path / "s.jsonl", [
        msg("user", ["bare string", 3, None, {"type": "text", "text": "ok"}, {"type": "mystery"}]),
        msg("assistant", 42),
        {"type": "user", "message": "not a dict"},
        '{"type":"assistant","message":{"role":"assistant","content":"cut off',
    ])
    items = read_items(path)[0]
    assert [i["text"] for i in items] == ["ok"]


def test_rows_the_cli_writes_for_its_own_command_are_not_messages(tmp_path):
    path = write(tmp_path / "s.jsonl", [
        msg("user", "before"), {"type": "system", "subtype": "compact_boundary"},
        msg("user", "This session is being continued...", isCompactSummary=True),
        msg("user", "<local-command-caveat>The command below was run directly in Claude Code.</local-command-caveat>", isMeta=True),
        msg("user", "<command-name>/compact</command-name>\n  <command-message>compact</command-message>"),
        msg("user", "<local-command-stdout>Compacted </local-command-stdout>"),
        msg("user", [{"type": "text", "text": "<local-command-stdout>Compacted </local-command-stdout>"}]),
        msg("user", "after")])
    items, _, earlier, compactions = read_items(path)
    assert [(i["kind"], i["text"][:5]) for i in items] == [("summary", "This "), ("text", "after")]
    assert (earlier, compactions) == (0, 1)


def test_last_answer_is_the_last_main_thread_answer_not_later_than_the_time(tmp_path):
    a, b, c, d = ("11111111-0000-4000-8000-00000000000%d" % i for i in range(4))
    path = write(tmp_path / "s.jsonl", [
        msg("user", "q", uuid="u0", timestamp="2026-12-21T10:00:00.000Z"),
        msg("assistant", "a", uuid=a, timestamp="2026-12-21T10:00:01.000Z"),
        msg("assistant", "b", uuid=b, timestamp="2026-12-21T10:00:05.000Z"),
        msg("assistant", "side", uuid=c, timestamp="2026-12-21T10:00:06.000Z", isSidechain=True),
        msg("user", "later", uuid="u1", timestamp="2026-12-21T10:00:07.000Z"),
        "not json",
        msg("assistant", "after", uuid=d, timestamp="2026-12-21T10:00:09.000Z"),
    ])
    assert last_answer(path, "2026-12-21T10:00:08.123456Z") == b  # the run's own clock has microseconds
    assert last_answer(path, "2026-12-21T10:00:05.000000Z") == b  # equal counts as "not later"
    assert last_answer(path, "2026-12-21T10:00:02.000000Z") == a
    assert last_answer(path, "2026-12-21T10:00:00.500000Z") is None


def test_last_answer_is_none_for_an_unusable_time_or_uuid(tmp_path):
    path = write(tmp_path / "s.jsonl", [msg("assistant", "a", uuid="--flag", timestamp="2026-12-21T10:00:01.000Z")])
    assert last_answer(path, "2026-12-21T10:00:09.000000Z") is None
    assert last_answer(path, "yesterday") is None
