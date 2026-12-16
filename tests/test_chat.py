import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from nova import chat
from nova.brain import BrainError, BrainStats
from nova.chat import (
    Deps,
    build_messages,
    estimate_tokens,
    load_persona,
    route,
    run_turn,
)
from nova.index import Hit, Index
from nova.memory import MemoryFailed
from nova.net import Outbound
from nova.store import open_db


class FakeBrain:
    name = "local"
    model = "fake:1"
    num_predict = 300

    def __init__(self, *scripts):
        self.scripts = list(scripts)
        self.calls = []
        self.closed = False

    async def stream(self, messages, num_predict):
        self.calls.append((messages, num_predict))
        script = self.scripts.pop(0) if self.scripts else ["An ", "answer."]
        if isinstance(script, Exception):
            raise script
        finished = False
        try:
            for delta in script:
                yield delta
            yield BrainStats("fake:1", 47, len(script), 0)
            finished = True
        finally:
            if not finished:
                self.closed = True


class FakeShelf:
    live = "local"

    def __init__(self, brain):
        self.brain = brain

    def get(self):
        return self.brain


def make_deps(corpus_cfg, brain, remember=None):
    db = open_db(corpus_cfg.db_path)
    index = Index(db, corpus_cfg)
    index.refresh()

    async def no_remember(text):
        raise AssertionError("remember was not expected")

    return Deps(db=db, cfg=corpus_cfg, index=index, shelf=FakeShelf(brain),
                outbound=Outbound(), remember=remember or no_remember)


async def events(deps, text, conversation_id=None):
    return [event async for event in run_turn(deps, conversation_id, text)]


def names(evts):
    return [name for name, _ in evts]


def payload(evts, name):
    return next(data for n, data in evts if n == name)


def hit(i, chars=700):
    return Hit(f"note:{i}", "note", f"title-{i}", "x" * chars, 10.0 - i)


# -- route ---------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("Remember that the finish window is 900 ms", ("remember", "the finish window is 900 ms")),
    ("nova, note to self: buy a mic", ("remember", "buy a mic")),
    ("Hey NOVA don't let me forget, the dentist is on Friday", ("remember", "the dentist is on Friday")),
    ("remember that", ("remember", "")),
    ("what do you remember about voice", ("chat", "what do you remember about voice")),
    ("do you remember that thing", ("chat", "do you remember that thing")),
])
def test_route(text, expected):
    assert route(text) == expected


@pytest.mark.parametrize("text", [
    # the review's must-route probes
    "co dziś zjemy", "coś z makaronem na dziś", "co zrobić z cukinii", "pomysł na zupę", "plan jedzenia na tydzień",
    "what should I make tonight", "what can I make with chicken", "I want soup", "give me something to bake",
    "co na obiad", "przepisy wegetariańskie na kolację", "dinner ideas", "vegetarian recipes", "meal ideas",
    # more phrasings of the same rule
    "Co na obiad dziś?", "Zaproponuj kolację z kurczakiem", "Śniadanie na jutro, coś szybkiego",
    "Szybki przepis na zupę", "ZAPLANUJ JADŁOSPIS na tydzień", "co zjesc wieczorem", "co ugotować z kurczaka",
    "Daj mi pomysł na śniadanie", "zaproponuj kolację wegetariańską", "jakieś dania wegetariańskie",
    "danie z ryżem", "plan posilkow na tydzien", "Suggest a dinner with rice", "Give me a RECIPE for soup",
    "lunch ideas", "suggest dinner ideas", "meal ideas for the week", "what should I cook?",
    "something to cook for dinner", "co zrobić na kolację",
])
def test_route_meal_requests(text):
    assert route(text) == ("meal", text)


@pytest.mark.parametrize("text", [
    # the review's must-not-route probes
    "what's on my shopping list for work", "danie główne w prezentacji", "cook up a plan for the backlog",
    "plan na tydzień w pracy", "how do I cook the logs in nova", "obiad z szefem jutro o 13",
    "lunch meeting with Tom at 12", "did I cook the books", "przepis na sukces w projekcie",
    "remind me about dinner with Anna on Friday", "what time is breakfast at the hotel", "the recipe for this deploy",
    "Is the meal plan feature broken?", "my dinner reservation", "kodeks pracy",
    # bare keywords and questions about NOVA or code
    "cook", "lunch", "danie", "shopping list", "zrób listę zakupów", "obiad w przyszłym miesiącu",
    "How does NOVA plan meals?", "where is the recipe code", "pokaż kod przepisu", "Nova, co na obiad?",
    "what's the weather", "cookie policy", "ask Daniel about it", "co zrobić z projektem",
])
def test_route_not_meal(text):
    assert route(text) == ("chat", text)


@pytest.mark.parametrize("text,expected", [
    ("chat: what should I cook?", ("chat", "what should I cook?")),
    ("Chat:co na obiad", ("chat", "co na obiad")),
    ("/chat co na obiad", ("chat", "co na obiad")),
    ("remember that I cook on Sundays", ("remember", "I cook on Sundays")),
])
def test_route_chat_bypass_and_remember_first(text, expected):
    assert route(text) == expected


# -- prompt assembly -----------------------------------------------------

def test_persona_within_budget():
    persona = load_persona()
    assert 40 < len(persona.split()) <= 300
    assert "sir" not in persona.lower().split()


def test_estimate_tokens_rounds_up():
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 2
    assert estimate_tokens("abc") == 1


def test_build_messages_order():
    messages, kept = build_messages(
        "PERSONA", [("q1", "a1"), ("q2", "a2")], [hit(0, 20), hit(1, 20)], "What now?", 2500)
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user", "assistant", "user"]
    assert messages[0]["content"] == "PERSONA"
    assert [m["content"] for m in messages[1:5]] == ["q1", "a1", "q2", "a2"]
    last = messages[-1]["content"]
    assert last.index('Note "title-0":') < last.index('Note "title-1":') < last.index("Question: What now?")
    assert kept == [hit(0, 20), hit(1, 20)]


def test_build_messages_prefix_is_stable():
    first, _ = build_messages("PERSONA", [("q", "a")], [hit(0)], "one?", 2500)
    second, _ = build_messages("PERSONA", [("q", "a")], [hit(3), hit(4)], "two?", 2500)
    assert first[:3] == second[:3]


def test_build_messages_without_hits_sends_only_the_question():
    messages, kept = build_messages("PERSONA", [], [], "good morning", 2500)
    assert messages[-1] == {"role": "user", "content": "good morning"} and kept == []


def test_budget_trim_drops_lowest():
    hits = [hit(i) for i in range(6)]
    messages, kept = build_messages("You are NOVA.", [], hits, "What?", 600)
    assert 1 <= len(kept) < 6
    assert kept == hits[: len(kept)]
    assert sum(estimate_tokens(m["content"]) for m in messages) <= 600


def test_budget_trim_then_drops_oldest_history():
    history = [(f"question {i} " + "q" * 300, "a" * 300) for i in range(4)]
    messages, kept = build_messages("You are NOVA.", history, [hit(0)], "What?", 500)
    assert sum(estimate_tokens(m["content"]) for m in messages) <= 500
    kept_questions = [m["content"] for m in messages if m["role"] == "user"][:-1]
    assert kept_questions and all(q.startswith("question 3") or q.startswith("question 2") for q in kept_questions)


# -- the turn ------------------------------------------------------------

async def test_chat_turn_events(corpus_cfg):
    brain = FakeBrain(["Backups go ", "to the USB drive."])
    deps = make_deps(corpus_cfg, brain)
    evts = await events(deps, "where do backups go?")
    assert names(evts) == ["conversation", "route", "sources", "token", "token", "done"]
    assert payload(evts, "route") == {"route": "chat"}
    assert payload(evts, "sources")["ids"][0] == "note:Notes/backup-drive.md"
    assert payload(evts, "sources")["notes"][0]["open_url"].startswith("obsidian://open?vault=")
    assert "backup-drive.md" in payload(evts, "sources")["notes"][0]["open_url"]
    done = payload(evts, "done")
    assert done["prompt_tokens"] == 47 and done["output_tokens"] == 2
    assert done["model"] == "fake:1" and done["trimmed"] == 0
    assert done["total_ms"] >= done["first_token_ms"] >= done["retrieve_ms"] >= 0
    row = deps.db.execute("SELECT * FROM turns").fetchone()
    assert row["status"] == "ok" and row["route"] == "chat"
    assert row["answer"] == "Backups go to the USB drive."
    assert json.loads(row["sources"]) == payload(evts, "sources")["ids"]
    assert json.loads(row["timings"])["prompt_tokens"] == 47
    conv = deps.db.execute("SELECT * FROM conversations").fetchone()
    assert conv["id"] == payload(evts, "conversation")["id"]
    assert conv["title"] == "where do backups go?"


async def test_notes_reach_the_brain(corpus_cfg):
    brain = FakeBrain()
    await events(make_deps(corpus_cfg, brain), "where do backups go?")
    messages, num_predict = brain.calls[0]
    assert messages[0]["content"] == load_persona()
    assert f'Note "backup-drive":\nFile: {corpus_cfg.vault_dir / "Notes/backup-drive.md"}\nBackups go' in messages[-1]["content"]
    assert messages[-1]["content"].rstrip().endswith("Question: where do backups go?")
    assert num_predict == 300


WARSAW = timezone(timedelta(hours=1), "CET")


async def test_the_prompt_carries_the_date_and_time_after_a_persona_that_never_changes(corpus_cfg):
    brain = FakeBrain()
    deps = make_deps(corpus_cfg, brain)
    deps.now = lambda: datetime(2026, 11, 25, 19, 2, tzinfo=WARSAW)
    evts = await events(deps, "what is today's date?")  # no note covers it: small talk
    assert payload(evts, "route") == {"route": "smalltalk"}
    deps.now = lambda: datetime(2026, 12, 1, 7, 5, tzinfo=WARSAW)
    await events(deps, "where do backups go?", payload(evts, "conversation")["id"])  # with notes
    (first, _), (second, _) = brain.calls
    assert first[-1]["content"] == "Now: Wednesday 25 November 2026, 19:02 CET\n\nwhat is today's date?"
    assert second[-1]["content"].startswith("Now: Tuesday 1 December 2026, 07:05 CET\n\nNotes:\n")
    assert first[0] == second[0] == {"role": "system", "content": load_persona()}  # the cached prefix is the same
    assert "Now:" in load_persona() and "2026" not in load_persona()  # the rule is there, the moment is not
    # ... and what is kept as history is the question alone
    assert second[1] == {"role": "user", "content": "what is today's date?"}


def test_build_messages_puts_the_clock_in_the_last_message_only():
    now = datetime(2026, 11, 25, 9, 0, tzinfo=WARSAW)
    messages, _ = build_messages("PERSONA", [("q", "a")], [hit(0)], "one?", 2500, now)
    assert [m["content"].startswith("Now: ") for m in messages] == [False, False, False, True]
    assert messages[-1]["content"].startswith("Now: Wednesday 25 November 2026, 09:00 CET\n\nNotes:\n")


async def test_smalltalk_sends_no_notes(corpus_cfg):
    brain = FakeBrain()
    evts = await events(make_deps(corpus_cfg, brain), "good morning")
    assert payload(evts, "route") == {"route": "smalltalk"}
    assert "sources" not in names(evts)
    last = brain.calls[0][0][-1]
    assert last["role"] == "user" and last["content"].startswith("Now: ") and last["content"].endswith("\n\ngood morning")
    assert "Notes:" not in last["content"]


async def test_existing_conversation_is_continued_without_a_new_event(corpus_cfg):
    deps = make_deps(corpus_cfg, FakeBrain())
    conv = payload(await events(deps, "where do backups go?"), "conversation")["id"]
    evts = await events(deps, "and the wifi adapter?", conv)
    assert "conversation" not in names(evts)
    assert deps.db.execute("SELECT count(*) FROM turns WHERE conversation_id=?", (conv,)).fetchone()[0] == 2


async def test_unknown_conversation_id_starts_a_new_one(corpus_cfg):
    evts = await events(make_deps(corpus_cfg, FakeBrain()), "good morning", "does-not-exist")
    assert payload(evts, "conversation")["id"] != "does-not-exist"


async def test_history_limited_to_four_exchanges(corpus_cfg):
    brain = FakeBrain()
    deps = make_deps(corpus_cfg, brain)
    conv = payload(await events(deps, "good morning"), "conversation")["id"]
    for i in range(5):
        await events(deps, f"hello number {i}", conv)
    await events(deps, "good evening", conv)
    messages, _ = brain.calls[-1]
    assert len(messages) == 1 + 4 * 2 + 1
    assert messages[1]["content"] == "hello number 1"


async def test_empty_answer_retries_once_with_900(corpus_cfg):
    brain = FakeBrain([], ["Second try."])
    evts = await events(make_deps(corpus_cfg, brain), "good morning")
    assert [n for _, n in brain.calls] == [300, 900]
    assert names(evts)[-2:] == ["token", "done"]


async def test_still_empty_after_retry_is_an_error(corpus_cfg):
    brain = FakeBrain([], [" "])
    deps = make_deps(corpus_cfg, brain)
    evts = await events(deps, "good morning")
    assert evts[-1] == ("error", {"message": "The model returned no text."})
    assert deps.db.execute("SELECT status FROM turns").fetchone()["status"] == "error"


async def test_brain_error_becomes_error_event(corpus_cfg):
    brain = FakeBrain(BrainError("Ollama is not answering at http://127.0.0.1:11434 (ConnectError). Is it running?"))
    deps = make_deps(corpus_cfg, brain)
    evts = await events(deps, "where do backups go?")
    assert evts[-1][0] == "error" and "Ollama is not answering" in evts[-1][1]["message"]
    assert "done" not in names(evts)
    assert deps.db.execute("SELECT status FROM turns").fetchone()["status"] == "error"


async def test_remember_success(corpus_cfg):
    brain = FakeBrain()
    seen = []

    async def remember(text):
        seen.append(text)
        return {"id": "abc12345-0000", "node": {"id": "fact:abc12345-0000", "links": []}}

    deps = make_deps(corpus_cfg, brain, remember)
    evts = await events(deps, "Remember that the finish window is 900 ms")
    assert names(evts) == ["conversation", "route", "token", "receipt", "done"]
    assert payload(evts, "route") == {"route": "remember"}
    assert payload(evts, "receipt") == {
        "kind": "memory", "id": "abc12345-0000",
        "node": {"id": "fact:abc12345-0000", "links": []}}
    assert seen == ["the finish window is 900 ms"] and brain.calls == []
    row = deps.db.execute("SELECT * FROM turns").fetchone()
    assert row["status"] == "ok" and row["answer"] == "Saved: the finish window is 900 ms"
    assert json.loads(row["sources"]) == ["fact:abc12345-0000"]


async def test_remember_failure_says_not_saved(corpus_cfg):
    async def remember(text):
        raise MemoryFailed("the memory store is not reachable")

    deps = make_deps(corpus_cfg, FakeBrain(), remember)
    evts = await events(deps, "remember that the sky is blue")
    assert "receipt" not in names(evts)
    assert payload(evts, "token")["text"] == "Not saved: the memory store is not reachable"
    assert deps.db.execute("SELECT status FROM turns").fetchone()["status"] == "error"


async def test_remember_empty_payload_asks(corpus_cfg):
    deps = make_deps(corpus_cfg, FakeBrain())
    evts = await events(deps, "remember that")
    assert payload(evts, "token")["text"].startswith("Remember what? There is no earlier answer")
    assert "receipt" not in names(evts)


async def test_cancel_closes_brain_and_records(corpus_cfg):
    brain = FakeBrain(["one ", "two ", "three"])
    deps = make_deps(corpus_cfg, brain)
    gen = run_turn(deps, None, "where do backups go?")
    seen = []
    async for event in gen:
        seen.append(event)
        if event[0] == "token":
            break
    await gen.aclose()
    assert brain.closed is True
    row = deps.db.execute("SELECT * FROM turns").fetchone()
    assert row["status"] == "cancelled" and row["answer"] == "one "


async def test_budget_trim_is_reported(corpus_cfg):
    deps = make_deps(replace(corpus_cfg, prompt_budget=1), FakeBrain())
    deps.cfg = replace(corpus_cfg, prompt_budget=1)
    evts = await events(deps, "where do backups go?")
    # nothing fits: the question is still asked, as small talk, and the trim is visible
    assert payload(evts, "route") == {"route": "smalltalk"}
    assert payload(evts, "done")["trimmed"] >= 1


def test_facts_and_skills_are_not_titled_by_their_own_text():
    hits = [
        Hit("fact:1", "fact", "The finish window is 900 ms", "The finish window is 900 ms", 9.0),
        Hit("skill:graft", "skill", "graft", "Live code navigation.", 8.0),
        Hit("note:a", "note", "voice-latency", "Voice needs a fast first word.", 7.0),
    ]
    messages, _ = build_messages("P", [], hits, "How long?", 2500)
    text = messages[-1]["content"]
    assert "Memory fact:\nThe finish window is 900 ms" in text
    assert 'Skill "graft":' in text and 'Note "voice-latency":' in text
    assert '"The finish' not in text and "<<<" not in text


async def test_long_question_gives_a_title_that_shows_it_was_cut(corpus_cfg):
    deps = make_deps(corpus_cfg, FakeBrain())
    await events(deps, "good morning " + "and a very long greeting that keeps going " * 4)
    title = deps.db.execute("SELECT title FROM conversations").fetchone()["title"]
    assert len(title) == 60 and title.endswith("…")


async def test_a_note_written_after_the_last_refresh_is_found(corpus_cfg):
    deps = make_deps(corpus_cfg, FakeBrain())
    (corpus_cfg.vault_dir / "Notes" / "printer-toner.md").write_text(
        "The laser printer toner is the TN-2420 cartridge, ordered from the office shop.\n")
    await events(deps, "which toner cartridge does the printer take?")
    messages, _ = deps.shelf.brain.calls[0]
    assert 'Note "printer-toner":' in messages[-1]["content"]


async def test_note_labels_written_by_the_model_never_reach_a_no_notes_reader(corpus_cfg):
    brain = FakeBrain(['Notes:\nMemory fact\n\nI live in ', 'Springfield. Skill "Projects"'])
    deps = make_deps(corpus_cfg, brain)
    evts = await events(deps, "zzqx where is my qqvv")
    assert payload(evts, "route")["route"] == "smalltalk"
    said = "".join(d["text"] for n, d in evts if n == "token")
    assert said == chat.NOTHING_STORED
    assert "Springfield" not in said and "Memory fact" not in said


async def test_a_plain_small_talk_answer_is_kept(corpus_cfg):
    deps = make_deps(corpus_cfg, FakeBrain(["Good ", "morning."]))
    evts = await events(deps, "zzqx good morning")
    assert "".join(d["text"] for n, d in evts if n == "token") == "Good morning."
