"""Commands (hands-free phase 1): sorting a sentence, read-back, and what each kind does.

Jev, the local model and Home Assistant are fakes; the Backlog is a file in the test's own vault.
"""

import asyncio
import json
import time
from dataclasses import replace
from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from nova import backlog, commands, home, runs, schedules, timewords
from nova.api import create_app
from nova.chat import MEAL_BYPASS, MEAL_NOTE, run_turn
from nova.config import Config
from nova.net import REASONS, Outbound
from nova.preflight import COMMAND_SENTENCE, commands_check, honest_list

from test_api import ApiShelf, parse_sse
from test_chat import FakeBrain, FakeShelf, make_deps, names, payload
from test_home import FakeHA
from test_jev import FakeTypeSafe, client as jev_client

SKILLS = {"graft"}


class FakeJev:
    """Stands in for jev.Jev: scripted answers, or None for "no opinion" (off, no key, an error)."""

    def __init__(self, answers=None, mode="on"):
        self.answers, self.calls = answers, []
        self.cfg = Config(jev_commands=mode)

    async def command(self, state, questions):
        self.calls.append((state, questions))
        return self.answers


def jev_says(sentence, kind, confidence=0.9, text="", when="", change="none", media="none", video=False,
             subject="none", target=""):
    """Jev's answers for `sentence`: the kind, and the places of `text` and `when` among its words."""
    words = sentence.split()

    def place(part):
        if not part:
            return "W1", "W1"
        first = next(i for i in range(len(words)) if words[i:i + len(part.split())] == part.split())
        return f"W{first + 1}", f"W{first + len(part.split())}"

    return {"kind": {"choice": kind, "confidence": confidence},
            "first": {"choice": place(text)[0]}, "last": {"choice": place(text)[1]},
            "has_time": {"noul": 0.95 if when else 0.03},
            "when_first": {"choice": place(when)[0]}, "when_last": {"choice": place(when)[1]},
            "change": {"choice": change, "confidence": 0.9},
            "media": {"choice": media, "confidence": 0.9}, "video": {"noul": 0.95 if video else 0.03},
            "subject": {"choice": subject, "confidence": 0.9},
            "target_first": {"choice": place(target)[0]}, "target_last": {"choice": place(target)[1]}}


def local_says(**found):
    return FakeBrain([json.dumps(found)])


async def sort(sentence, jev=None, brain=None):
    return await commands.understand(sentence, SKILLS, jev, FakeShelf(brain) if brain else None)


# -- fixed phrases: final, and no call ---------------------------------------------

@pytest.mark.parametrize("sentence,kind,fields", [
    ("start a run: tidy my downloads", "run", {"prompt": "tidy my downloads", "skill": None}),
    ("/run count to ten", "run", {"prompt": "count to ten", "skill": None}),
    ("run the graft skill: map the repo", "run", {"prompt": "map the repo", "skill": "graft"}),
    ("/graft who calls run_turn", "run", {"prompt": "who calls run_turn", "skill": "graft"}),
    ("Remember that the finish window is 900 ms", "remember", {"text": "the finish window is 900 ms"}),
    ("nova, note to self: buy a mic", "remember", {"text": "buy a mic"}),
    ("what should I cook tonight", "meal", {}),
    ("co na obiad", "meal", {}),
    ("add buy filters to my todo list", "todo", {"text": "buy filters"}),
    ("Add preflight test to my todo list.", "todo", {"text": "preflight test"}),
    ("hey NOVA, put call the dentist on the backlog", "todo", {"text": "call the dentist"}),
    ("add to my to-do list: renew the passport", "todo", {"text": "renew the passport"}),
    ("todo: water the plants", "todo", {"text": "water the plants"}),
    ("/todo water the plants", "todo", {"text": "water the plants"}),
    ("add a task: fix the bike", "todo", {"text": "fix the bike"}),
    ("dodaj kupić filtry do listy zadań", "todo", {"text": "kupić filtry"}),
    ("Dodaj zadzwonić do dentysty na listę zadań", "todo", {"text": "zadzwonić do dentysty"}),
    ("dopisz odnowić paszport do todo", "todo", {"text": "odnowić paszport"}),
    ("dodaj do listy zadan: podlać kwiaty", "todo", {"text": "podlać kwiaty"}),
    ("dodaj zadanie naprawić rower", "todo", {"text": "naprawić rower"}),
    ("nowe zadanie: wymienić żarówkę", "todo", {"text": "wymienić żarówkę"}),
])
async def test_fixed_phrases_are_final_and_make_no_call(sentence, kind, fields):
    jev, brain = FakeJev(jev_says(sentence, "question")), FakeBrain()
    command = await sort(sentence, jev, brain)
    assert (command.kind, command.fields, command.sorted_by, command.note) == (kind, fields, "fixed", "")
    assert jev.calls == [] and brain.calls == []


@pytest.mark.parametrize("sentence", [
    "how do I add items to my todo list?", "what is a todo list", "add 2 to the backlog count",
    "dodaj mi otuchy", "the todo list is long", "run the unknown skill",
])
async def test_other_wording_is_not_a_fixed_phrase(sentence):
    assert commands.fixed(sentence, SKILLS) is None


@pytest.mark.parametrize("sentence", ["chat: add milk to my todo list", "/chat start a run: x", "Chat:co na obiad"])
async def test_a_chat_prefix_skips_sorting(sentence):
    jev, brain = FakeJev(jev_says(sentence, "todo", text=sentence.split()[-1])), FakeBrain()
    command = await sort(sentence, jev, brain)
    assert command.kind == "question" and jev.calls == [] and brain.calls == []


# -- Jev ---------------------------------------------------------------------------

@pytest.mark.parametrize("sentence,says,kind,fields", [
    ("I need to buy filters at some point", dict(kind="todo", text="buy filters"), "todo", {"text": "buy filters"}),
    ("make a note the plumber comes Friday", dict(kind="remember", text="the plumber comes Friday"),
     "remember", {"text": "the plumber comes Friday"}),
    ("have an agent refactor the kitchen planner", dict(kind="run", text="refactor the kitchen planner"),
     "run", {"prompt": "refactor the kitchen planner", "skill": None}),
    ("schedule a backup check every Monday at 8", dict(kind="schedule", text="a backup check", when="every Monday at 8"),
     "schedule", {"prompt": "a backup check", "when": "every Monday at 8"}),
    ("turn off the desk lamp", dict(kind="home", text="desk lamp", change="off"),
     "home", {"device": "desk lamp", "change": "off", "value": None}),
    ("set heating to 21", dict(kind="home", text="heating", change="temperature"),
     "home", {"device": "heating", "change": "temperature", "value": 21.0}),
    ("got anything nice for supper", dict(kind="meal"), "meal", {}),
    ("why is the sky blue", dict(kind="question"), "question", {}),
])
async def test_jev_sorts_each_kind(sentence, says, kind, fields):
    jev, brain = FakeJev(jev_says(sentence, **says)), FakeBrain()
    command = await sort(sentence, jev, brain)
    assert (command.kind, command.fields, command.sorted_by, command.note) == (kind, fields, "jev", "")
    assert command.confidence == 0.9
    assert brain.calls == []  # Jev answered: the local model is not asked
    state, questions = jev.calls[0]
    assert set(state) == {"sentence", "words"} and state["sentence"] == sentence  # the sentence only
    assert list(questions["kind"]["criteria"]) == list(commands.KINDS)
    assert list(questions["first"]["criteria"]) == list(state["words"])


async def test_jev_below_confidence_is_a_question():
    sentence = "maybe buy filters or not"
    jev, brain = FakeJev(jev_says(sentence, "todo", confidence=0.59, text="buy filters")), FakeBrain()
    command = await sort(sentence, jev, brain)
    assert (command.kind, command.sorted_by) == ("question", "jev") and brain.calls == []


@pytest.mark.parametrize("answers", [
    {"kind": {"choice": "todo", "confidence": 0.9}, "first": {"choice": "W4"}, "last": {"choice": "W2"}},
    {"kind": {"choice": "todo", "confidence": 0.9}},
    {"kind": {"choice": "home", "confidence": 0.9}, "first": {"choice": "W1"}, "last": {"choice": "W2"},
     "change": {"choice": "none"}},
    {"kind": {"choice": "dance", "confidence": 0.9}, "first": {"choice": "W1"}, "last": {"choice": "W2"}},
])
async def test_jev_answers_that_cannot_be_used_are_a_question(answers):
    assert (await sort("please do the usual thing now", FakeJev(answers))).kind == "question"


async def test_a_schedules_time_leaves_its_job_but_a_todo_keeps_its_day():
    sentence = "tomorrow at 9 start a run that updates the dependencies"
    answers = jev_says(sentence, "schedule", text=sentence, when="tomorrow at 9")
    assert (await sort(sentence, FakeJev(answers))).fields == {
        "prompt": "start a run that updates the dependencies", "when": "tomorrow at 9"}
    sentence = "I should call the dentist on Friday"
    answers = jev_says(sentence, "todo", text="call the dentist on Friday", when="on Friday")
    assert (await sort(sentence, FakeJev(answers))).fields == {"text": "call the dentist on Friday"}


def test_the_jev_switch_for_commands_is_read_from_the_config(tmp_path):
    from nova.config import load_config

    cfg = load_config(tmp_path / "none.toml")
    assert (cfg.jev_commands, cfg.jev_commands_daily_max) == ("on", 500)
    (tmp_path / "nova.toml").write_text('[jev]\ncommands = "off"\ncommands_daily_max = 50\n')
    cfg = load_config(tmp_path / "nova.toml")
    assert (cfg.jev_commands, cfg.jev_commands_daily_max) == ("off", 50)


async def test_jev_sees_the_sentence_redacted_but_the_command_keeps_the_words():
    sentence = "add mail bob@example.com about filters to the plan"
    answers = jev_says(sentence, "todo", text="mail bob@example.com about filters")
    jev = FakeJev(answers)
    command = await sort(sentence, jev)
    assert "bob@example.com" not in json.dumps(jev.calls[0][0]) and "[email]" in jev.calls[0][0]["sentence"]
    assert command.fields == {"text": "mail bob@example.com about filters"}


async def test_a_long_text_is_a_question_without_a_call():
    jev = FakeJev()
    assert (await sort("word " * 61, jev)).kind == "question" and jev.calls == []


# -- the real Jev client's command lane (TypeSafe is a fake transport) ------------------

async def test_command_lane_asks_once_with_its_own_reason_and_logs_no_sentence(tmp_path):
    sentence = "turn off the desk lamp"
    fake = FakeTypeSafe(jev_says(sentence, "home", text="desk lamp", change="off"))
    j, cfg, outbound = jev_client(tmp_path, fake)
    command = await commands.understand(sentence, SKILLS, j, FakeShelf(FakeBrain()))
    assert (command.kind, command.sorted_by) == ("home", "jev")
    assert len(fake.calls) == 1 and set(fake.calls[0]["body"]["state"]) == {"sentence", "words"}
    assert outbound.connections()[0]["reason"] == "jev.command"
    log = (cfg.data_dir / "jev" / "commands.jsonl").read_text()
    assert '"kind": "home"' in log and '"called": true' in log and "lamp" not in log


@pytest.mark.parametrize("changes,status,key,why", [
    ({"jev_commands": "off"}, 200, "test-key", "off"),
    ({}, 200, "", "no key"),
    ({"jev_commands_daily_max": 1}, 200, "test-key", "daily cap"),
    ({}, 500, "test-key", "an error"),
    ({"jev_commands": "shadow"}, 200, "test-key", "shadow: asked and logged, not followed"),
])
async def test_without_jev_the_local_model_sorts_and_the_answer_says_so(tmp_path, changes, status, key, why):
    sentence = "I need to buy filters at some point"
    fake = FakeTypeSafe(jev_says(sentence, "question"), status=status)
    j, cfg, _ = jev_client(tmp_path, fake, **changes)
    j.key = key
    if why == "daily cap":  # today's one call was already made
        j._log("commands", {"mode": "on", "called": True, "kind": "question"})
    brain = local_says(kind="todo", text="buy filters", when="", change="")
    command = await commands.understand(sentence, SKILLS, j, FakeShelf(brain))
    assert (command.kind, command.fields, command.sorted_by) == ("todo", {"text": "buy filters"}, "local")
    switched_off = why in ("off", "shadow: asked and logged, not followed")
    assert command.note == (commands.JEV_OFF if switched_off else commands.JEV_SILENT)
    assert "did not answer" not in commands.JEV_OFF and "switched off for commands" in commands.JEV_OFF
    assert len(fake.calls) == (1 if why in ("an error", "shadow: asked and logged, not followed") else 0)
    assert brain.calls[0][0][1] == {"role": "user", "content": sentence}


@pytest.mark.parametrize("script", [
    ["I think this is a todo."], ['{"kind": "sing", "text": "x"}'], ['{"kind": "todo", "text": "buy a pony"}'],
    ['{"kind": "todo", "text": ""}'], ["{not json}"], RuntimeError,
])
async def test_when_both_sorters_fail_it_is_a_question(script):
    from nova.brain import BrainError

    brain = FakeBrain(BrainError("Ollama is not answering") if script is RuntimeError else script)
    command = await sort("I need to buy filters at some point", FakeJev(None), brain)
    assert command.kind == "question"


async def test_a_cloud_brain_is_never_asked_to_sort():
    brain = local_says(kind="todo", text="buy filters")
    brain.where = "cloud"
    assert (await sort("I need to buy filters", FakeJev(None), brain)).kind == "question" and brain.calls == []


# -- time words ---------------------------------------------------------------------

NOW = datetime(2026, 11, 25, 10, 0).astimezone()  # a Wednesday


@pytest.mark.parametrize("words,cron", [
    ("every day at 7", "0 7 * * *"), ("daily at 7:15", "15 7 * * *"), ("every weekday at 8", "0 8 * * mon-fri"),
    ("every Monday at 8", "0 8 * * mon"), ("every monday and friday at 8am", "0 8 * * mon,fri"),
    ("mondays at 8 pm", "0 20 * * mon"), ("every sunday at noon", "0 12 * * sun"),
    ("codziennie o 7", "0 7 * * *"), ("co poniedziałek o 8", "0 8 * * mon"), ("w każdy piątek o 16:30", "30 16 * * fri"),
    ("w dni robocze o 9", "0 9 * * mon-fri"), ("co środę o 20", "0 20 * * wed"), ("co dzień o 6.45", "45 6 * * *"),
])
def test_repeating_time_words_become_cron(words, cron):
    when = timewords.parse(words, NOW)
    assert when.cron == cron and when.at is None and when.said.startswith("every ")
    schedules.trigger(when.cron)  # a cron line the scheduler accepts


@pytest.mark.parametrize("words,stamp", [
    ("tomorrow at 15:00", "2026-11-26 15:00"), ("today at 18", "2026-11-25 18:00"), ("at 9:30", "2026-11-26 09:30"),
    ("at 3 pm", "2026-11-25 15:00"), ("monday at 8", "2026-11-30 08:00"), ("on wednesday at 9", "2026-12-02 09:00"),
    ("wednesday at 11", "2026-11-25 11:00"), ("in 5 minutes", "2026-11-25 10:05"), ("in 2 hours", "2026-11-25 12:00"),
    ("in an hour", "2026-11-25 11:00"), ("in half an hour", "2026-11-25 10:30"), ("at 8 in the evening", "2026-11-25 20:00"),
    ("the day after tomorrow at noon", "2026-11-27 12:00"),
    ("50 minutes from now", "2026-11-25 10:50"), ("2 hours from now", "2026-11-25 12:00"),
    ("an hour from now", "2026-11-25 11:00"), ("half an hour from now", "2026-11-25 10:30"),
    ("today 11 a.m.", "2026-11-25 11:00"), ("today at 3 p.m.", "2026-11-25 15:00"), ("tomorrow 10 a.m.", "2026-11-26 10:00"),
    ("at 3 p.m. tomorrow", "2026-11-26 15:00"),
    ("jutro o 15:00", "2026-11-26 15:00"), ("dziś o 18", "2026-11-25 18:00"), ("dzisiaj o 18:30", "2026-11-25 18:30"),
    ("w poniedziałek o 8", "2026-11-30 08:00"), ("we wtorek o 9.15", "2026-12-01 09:15"), ("za 2 godziny", "2026-11-25 12:00"),
    ("za 10 minut", "2026-11-25 10:10"), ("za godzinę", "2026-11-25 11:00"), ("za pół godziny", "2026-11-25 10:30"),
    ("pojutrze o 12", "2026-11-27 12:00"), ("o 8 wieczorem", "2026-11-25 20:00"), ("jutro o 7 rano", "2026-11-26 07:00"),
])
def test_one_time_words_become_a_local_date_and_time(words, stamp):
    when = timewords.parse(words, NOW)
    assert when.cron is None and when.at.strftime("%Y-%m-%d %H:%M") == stamp and when.at.tzinfo is not None
    assert when.said == f"on {when.at:%A} {when.at.day} {when.at:%B %Y} at {when.at:%H:%M}"


@pytest.mark.parametrize("words", [
    "", "tomorrow", "soon", "next week", "every monday", "every day", "every second monday at 8", "at 25:00",
    "tomorrow at 8 or 9", "today at 8", "tomorrow at 13 pm", "in 0 minutes", "8", "jutro", "kiedyś", "co jakiś czas",
    "monday and friday at 8", "every day tomorrow at 8", "w przyszłym tygodniu",
])
def test_words_that_are_not_a_time_are_none(words):
    assert timewords.parse(words, NOW) is None


# -- yes and no ---------------------------------------------------------------------

@pytest.mark.parametrize("text,reply", [
    ("yes", "yes"), ("Yes.", "yes"), ("tak", "yes"), ("go ahead", "yes"), ("yes, go ahead", "yes"), ("OK", "yes"),
    ("Tak, zrób to!", "yes"), ("hey nova, yes", "yes"), ("do it", "yes"),
    ("no", "no"), ("Nie.", "no"), ("cancel", "no"), ("never mind", "no"), ("anuluj", "no"), ("no, cancel", "no"),
    ("yes but later", None), ("what time is it", None), ("no idea what that is", None), ("", None),
])
def test_yes_no(text, reply):
    assert commands.yes_no(text) == reply


# -- turns --------------------------------------------------------------------------

def alive(db):
    runs.write_heartbeat(db, 1234, 0, {"backends": {"claude": True, "opencode": True, "ollama": False},
                                       "models": {"opencode": ["opencode/a"]}, "pin": None, "max_parallel": 2})


async def turn(deps, text, conversation_id=None, **flags):
    return [event async for event in run_turn(deps, conversation_id, text, **flags)]


def said(evts):
    return "".join(data["text"] for name, data in evts if name == "token")


def conversation_of(evts):
    return payload(evts, "conversation")["id"]


def backlog_items(cfg):
    text, _ = backlog.read(cfg.vault_dir / backlog.BACKLOG_FILE)
    conf = backlog.parse_config(backlog.read(cfg.vault_dir / backlog.CONFIG_FILE)[0])
    return [(item.text, item.category) for item in backlog.parse(text or "", conf)]


# todo: acts at once

async def test_a_todo_is_added_to_the_backlog_at_once(corpus_cfg):
    deps = make_deps(corpus_cfg, FakeBrain())
    evts = await turn(deps, "add buy filters to my todo list")
    assert names(evts) == ["conversation", "route", "token", "receipt", "done"]
    assert payload(evts, "route") == {"route": "todo"}
    assert said(evts) == "Added to the backlog (Other): buy filters"
    assert payload(evts, "receipt") == {"kind": "todo", "id": "Backlog.md", "text": "buy filters", "category": "Other"}
    assert backlog_items(corpus_cfg) == [("buy filters", "Other")]
    row = deps.db.execute("SELECT route, status, answer FROM turns").fetchone()
    assert (row["route"], row["status"]) == ("todo", "ok") and deps.pending == {}
    await turn(deps, "dodaj kupić mleko do listy zadań")
    assert backlog_items(corpus_cfg) == [("buy filters", "Other"), ("kupić mleko", "Other")]


async def test_a_todo_takes_a_category_the_sentence_names(corpus_cfg):
    deps = make_deps(corpus_cfg, FakeBrain())
    evts = await turn(deps, "add finish week 3 to my home todo list")
    assert said(evts) == "Added to the backlog (Home): finish week 3"
    assert backlog_items(corpus_cfg) == [("finish week 3", "Home")]


async def test_a_todo_retries_once_when_obsidian_changed_the_file(corpus_cfg, monkeypatch):
    deps = make_deps(corpus_cfg, FakeBrain())
    path = corpus_cfg.vault_dir / backlog.BACKLOG_FILE
    path.write_text(backlog.add("", "older task", None, backlog.default_config()))
    real_read, reads = backlog.read, []

    def read_then_obsidian_edits(p):
        found = real_read(p)
        if p == path:
            reads.append(1)
            if len(reads) == 1:  # Obsidian saves between NOVA's read and its write
                path.write_text(backlog.add(found[0], "added in Obsidian", None, backlog.default_config()))
        return found

    monkeypatch.setattr(backlog, "read", read_then_obsidian_edits)
    evts = await turn(deps, "add buy filters to my todo list")
    assert said(evts) == "Added to the backlog (Other): buy filters" and len(reads) == 2
    assert [text for text, _ in backlog_items(corpus_cfg)] == ["older task", "added in Obsidian", "buy filters"]


async def test_a_todo_that_cannot_be_written_says_not_added(corpus_cfg, monkeypatch):
    deps = make_deps(corpus_cfg, FakeBrain())

    def always_changed(path, text, expected):
        raise backlog.BacklogError("Backlog.md changed in Obsidian since NOVA read it. Reload and try again.", 409)

    monkeypatch.setattr(backlog, "write", always_changed)
    evts = await turn(deps, "add buy filters to my todo list")
    assert said(evts).startswith("Not added: Backlog.md changed in Obsidian")
    assert "receipt" not in names(evts) and backlog_items(corpus_cfg) == []
    assert deps.db.execute("SELECT status FROM turns").fetchone()["status"] == "error"
    no_vault = replace(deps, cfg=replace(corpus_cfg, vault_dir=None))
    assert said(await turn(no_vault, "todo: buy filters")).startswith("Not added: no vault")


# run: read back, then yes / no / something else / too late

async def read_back_a_run(corpus_cfg):
    deps = make_deps(corpus_cfg, FakeBrain())
    alive(deps.db)
    evts = await turn(deps, "start a run: tidy my downloads")
    assert names(evts) == ["conversation", "route", "confirm", "token", "done"]
    assert said(evts) == "Start a run: tidy my downloads. Go ahead?"
    assert payload(evts, "confirm") == {"kind": "run", "prompt": "tidy my downloads", "skill": None,
                                        "text": "Start a run: tidy my downloads. Go ahead?"}
    assert runs.list_runs(deps.db) == []
    return deps, conversation_of(evts)


@pytest.mark.parametrize("yes", ["yes", "tak", "Go ahead.", "ok, do it"])
async def test_a_run_starts_after_a_yes(corpus_cfg, yes):
    deps, cid = await read_back_a_run(corpus_cfg)
    evts = await turn(deps, yes, cid)
    [run] = runs.list_runs(deps.db)
    assert (run.prompt, run.conversation_id) == ("tidy my downloads", cid)
    assert payload(evts, "receipt") == {"kind": "run", "id": run.id, "backend": "opencode"}
    assert said(evts) == f"Started run {run.id} on opencode." and payload(evts, "done") == {"run_id": run.id}
    assert said(await turn(deps, "yes", cid)) != said(evts) and len(runs.list_runs(deps.db)) == 1  # one yes, one run


@pytest.mark.parametrize("no", ["no", "nie", "cancel"])
async def test_a_no_drops_the_run_and_says_so(corpus_cfg, no):
    deps, cid = await read_back_a_run(corpus_cfg)
    evts = await turn(deps, no, cid)
    assert said(evts) == "Cancelled. Nothing was done." and payload(evts, "route") == {"route": "cancelled"}
    assert runs.list_runs(deps.db) == [] and deps.pending == {}
    await turn(deps, "yes", cid)
    assert runs.list_runs(deps.db) == []


async def test_anything_else_drops_the_run_and_is_a_new_sentence(corpus_cfg):
    deps, cid = await read_back_a_run(corpus_cfg)
    evts = await turn(deps, "what do we know about the wifi adapter", cid)
    assert payload(evts, "route")["route"] in ("chat", "smalltalk") and deps.pending == {}
    await turn(deps, "yes", cid)  # too late: nothing waits any more
    assert runs.list_runs(deps.db) == []
    evts = await turn(deps, "start a run: tidy my downloads", cid)
    evts = await turn(deps, "add buy filters to my todo list", cid)  # a new command replaces the waiting one
    assert backlog_items(corpus_cfg) == [("buy filters", "Other")] and deps.pending == {}


async def test_a_yes_after_two_minutes_does_nothing(corpus_cfg):
    deps, cid = await read_back_a_run(corpus_cfg)
    deps.pending[cid].created -= commands.PENDING_S + 1
    evts = await turn(deps, "yes", cid)
    assert said(evts).startswith("Nothing was done: that waited more than two minutes")
    assert runs.list_runs(deps.db) == [] and deps.pending == {}


async def test_a_run_with_the_runner_down_says_not_started(corpus_cfg):
    deps = make_deps(corpus_cfg, FakeBrain())
    cid = conversation_of(await turn(deps, "start a run: tidy my downloads"))
    evts = await turn(deps, "yes", cid)
    assert said(evts).startswith("Not started: NOVA's runner is not running") and "receipt" not in names(evts)


async def test_just_answer_and_the_run_button_keep_their_meaning(corpus_cfg):
    deps, cid = await read_back_a_run(corpus_cfg)
    evts = await turn(deps, "start a run: tidy my downloads", cid, answer=True)  # "Just answer"
    assert payload(evts, "route")["route"] in ("chat", "smalltalk") and deps.pending == {}
    evts = await turn(deps, "tidy my downloads", cid, run=True)  # the Run button: no question asked
    assert names(evts) == ["route", "receipt", "token", "done"] and len(runs.list_runs(deps.db)) == 1


async def test_a_meal_request_is_proposed_exactly_as_before(corpus_cfg):
    deps = make_deps(corpus_cfg, FakeBrain())
    evts = await turn(deps, "co na obiad")
    assert evts == [("route", {"route": "confirm-run"}),
                    ("confirm", {"prompt": "co na obiad", "skill": "kitchen-meals", "note": MEAL_NOTE,
                                 "bypass": MEAL_BYPASS})]
    assert deps.pending == {} and deps.db.execute("SELECT count(*) FROM conversations").fetchone()[0] == 0


async def test_a_meal_request_by_voice_is_read_back_as_a_run_with_the_meal_skill(corpus_cfg):
    deps = make_deps(corpus_cfg, FakeBrain())
    alive(deps.db)
    evts = await turn(deps, "co na obiad?", voice=True)
    assert payload(evts, "route") == {"route": "confirm-run"} and runs.list_runs(deps.db) == []
    assert said(evts) == "Start a run to find meals: co na obiad? Go ahead?"
    assert payload(evts, "confirm")["skill"] == "kitchen-meals"
    evts = await turn(deps, "yes", payload(evts, "conversation")["id"], voice=True)
    (run,) = runs.list_runs(deps.db)
    assert (run.prompt, run.skill) == ("co na obiad?", "kitchen-meals") and said(evts).startswith(f"Started run {run.id}")


async def test_a_run_jev_sorted_is_read_back_too(corpus_cfg):
    sentence = "have an agent refactor the kitchen planner"
    jev = FakeJev(jev_says(sentence, "run", text="refactor the kitchen planner"))
    deps = replace(make_deps(corpus_cfg, FakeBrain()), jev=jev)
    alive(deps.db)
    evts = await turn(deps, sentence)
    assert said(evts) == "Start a run: refactor the kitchen planner. Go ahead?"
    await turn(deps, "tak", conversation_of(evts))
    assert [r.prompt for r in runs.list_runs(deps.db)] == ["refactor the kitchen planner"]
    assert len(jev.calls) == 1  # the yes is not sorted


async def test_remember_and_questions_through_jev_behave_as_today(corpus_cfg):
    sentence = "make a note the plumber comes Friday"
    kept = []

    async def remember(text):
        kept.append(text)
        return {"id": "abc12345-1", "node": {"id": "fact:abc12345-1", "kind": "fact", "grp": "memory",
                                             "title": text, "excerpt": text, "path": None}}

    brain = FakeBrain()
    deps = replace(make_deps(corpus_cfg, brain, remember=remember),
                   jev=FakeJev(jev_says(sentence, "remember", text="the plumber comes Friday")))
    evts = await turn(deps, sentence)
    assert names(evts) == ["conversation", "route", "token", "receipt", "done"]
    assert kept == ["the plumber comes Friday"] and said(evts) == "Saved: the plumber comes Friday"
    deps = replace(deps, jev=FakeJev(jev_says("why is the sky blue", "question")))
    evts = await turn(deps, "why is the sky blue")
    assert payload(evts, "route")["route"] in ("chat", "smalltalk") and said(evts) == "An answer."
    assert len(brain.calls) == 1  # one model call for the answer, none for sorting


async def test_a_todo_the_local_model_sorted_is_read_back_and_names_the_sorter(corpus_cfg):
    brain = local_says(kind="todo", text="buy filters", when="", change="")
    deps = replace(make_deps(corpus_cfg, brain), jev=FakeJev(None))
    evts = await turn(deps, "I need to buy filters at some point")
    assert said(evts) == f"Add to your todo list: buy filters. {commands.JEV_SILENT} Go ahead?"
    assert payload(evts, "confirm")["kind"] == "todo" and backlog_items(corpus_cfg) == []
    evts = await turn(deps, "yes", conversation_of(evts))
    assert said(evts) == "Added to the backlog (Other): buy filters"
    assert backlog_items(corpus_cfg) == [("buy filters", "Other")]


async def test_a_fact_the_local_model_sorted_is_read_back_before_it_is_saved(corpus_cfg):
    kept = []

    async def remember(text):
        kept.append(text)
        return {"id": "abc12345-1", "node": {"id": "fact:abc12345-1"}}

    brain = local_says(kind="remember", text="the plumber comes Friday", when="", change="")
    deps = replace(make_deps(corpus_cfg, brain, remember=remember), jev=FakeJev(None))
    evts = await turn(deps, "make a note the plumber comes Friday")
    assert said(evts) == f"Remember: the plumber comes Friday. {commands.JEV_SILENT} Go ahead?" and kept == []
    evts = await turn(deps, "tak", conversation_of(evts))
    assert kept == ["the plumber comes Friday"] and said(evts) == "Saved: the plumber comes Friday"
    assert payload(evts, "receipt") == {"kind": "memory", "id": "abc12345-1", "node": {"id": "fact:abc12345-1"}}


# schedule

async def schedule_deps(corpus_cfg, sentence, prompt, when):
    deps = replace(make_deps(corpus_cfg, FakeBrain()),
                   jev=FakeJev(jev_says(sentence, "schedule", text=prompt, when=when)))
    return deps, await turn(deps, sentence)


async def test_a_schedule_is_read_back_with_its_time_and_made_after_a_yes(corpus_cfg):
    deps, evts = await schedule_deps(corpus_cfg, "schedule a backup check every Monday at 8", "a backup check",
                                     "every Monday at 8")
    assert said(evts) == "Schedule a run: a backup check, every Monday at 08:00. Go ahead?"
    assert payload(evts, "route") == {"route": "confirm-schedule"} and payload(evts, "confirm")["kind"] == "schedule"
    assert schedules.list_schedules(deps.db) == []
    evts = await turn(deps, "yes", conversation_of(evts))
    [made] = schedules.list_schedules(deps.db)
    assert (made.prompt, made.cron, made.run_at, made.source) == ("a backup check", "0 8 * * mon", None, "custom")
    assert payload(evts, "receipt") == {"kind": "schedule", "id": made.id, "next_run_at": made.next_run_at}
    assert said(evts).startswith("Scheduled every Monday at 08:00: a backup check. Next run Mon ")


async def test_a_one_time_schedule_in_polish(corpus_cfg):
    deps, evts = await schedule_deps(corpus_cfg, "zaplanuj sprawdzenie kopii jutro o 15:00", "sprawdzenie kopii",
                                     "jutro o 15:00")
    assert " at 15:00. Go ahead?" in said(evts) and said(evts).startswith("Schedule a run: sprawdzenie kopii, on ")
    evts = await turn(deps, "tak", conversation_of(evts))
    [made] = schedules.list_schedules(deps.db)
    assert made.cron is None and datetime.fromisoformat(made.run_at).strftime("%H:%M") == "15:00"
    assert "does not fire" not in said(evts)


@pytest.mark.parametrize("when", ["", "soon"])
async def test_a_schedule_without_a_time_asks_when_and_makes_nothing(corpus_cfg, when):
    sentence = "schedule a backup check soon"
    deps, evts = await schedule_deps(corpus_cfg, sentence, "a backup check", when)
    assert said(evts).startswith("When?") and "confirm" not in names(evts)
    assert deps.pending == {} and schedules.list_schedules(deps.db) == []
    await turn(deps, "yes", conversation_of(evts))
    assert schedules.list_schedules(deps.db) == []


async def test_a_no_drops_the_schedule(corpus_cfg):
    deps, evts = await schedule_deps(corpus_cfg, "schedule a backup check every Monday at 8", "a backup check",
                                     "every Monday at 8")
    assert said(await turn(deps, "nie", conversation_of(evts))) == "Cancelled. Nothing was done."
    assert schedules.list_schedules(deps.db) == []


# home

HC = home.HomeConfig(url="http://127.0.0.1:8123", token="good-token")


def home_deps(corpus_cfg, sentence, device, change, connected=True):
    ha = FakeHA()
    if connected:
        home.write_config(corpus_cfg, HC)
    deps = replace(make_deps(corpus_cfg, FakeBrain()), outbound=Outbound(httpx.MockTransport(ha)),
                   jev=FakeJev(jev_says(sentence, "home", text=device, change=change)))
    return deps, ha


def actions(deps):
    return [dict(r) for r in deps.db.execute("SELECT actor, entity_id, service, ok FROM home_actions")]


async def test_one_matching_device_is_read_back_and_changed_after_a_yes(corpus_cfg):
    deps, ha = home_deps(corpus_cfg, "turn off the kitchen light", "kitchen light", "off")
    evts = await turn(deps, "turn off the kitchen light")
    assert said(evts) == "Turn off Kitchen light (light.kitchen). Go ahead?"
    assert payload(evts, "route") == {"route": "confirm-home"} and ha.calls == [] and actions(deps) == []
    evts = await turn(deps, "yes", conversation_of(evts))
    assert ha.calls == [("light.turn_off", {"entity_id": "light.kitchen"})]
    assert said(evts) == "Done: Kitchen light is off."
    assert payload(evts, "receipt") == {"kind": "home", "id": "light.kitchen", "service": "turn_off", "state": "off"}
    assert actions(deps) == [{"actor": "voice-command", "entity_id": "light.kitchen", "service": "turn_off", "ok": 1}]


async def test_no_matching_device_asks_which(corpus_cfg):
    deps, ha = home_deps(corpus_cfg, "turn off the desk lamp", "desk lamp", "off")
    evts = await turn(deps, "turn off the desk lamp")
    assert said(evts) == 'Which device? I found nothing called "desk lamp" that takes "off". Nothing was changed.'
    assert "confirm" not in names(evts) and deps.pending == {}
    await turn(deps, "yes", conversation_of(evts))
    assert ha.calls == []


async def test_several_matching_devices_asks_which_and_lists_them(corpus_cfg):
    deps, ha = home_deps(corpus_cfg, "turn on the light", "light", "on")
    evts = await turn(deps, "turn on the light")
    assert said(evts) == "Which one? Hall (light.hall), Kitchen light (light.kitchen). Nothing was changed."
    assert deps.pending == {} and ha.calls == []


async def test_a_sensitive_device_says_so_and_the_yes_confirms_it(corpus_cfg):
    deps, ha = home_deps(corpus_cfg, "open the garage", "garage", "open")
    evts = await turn(deps, "open the garage")
    assert said(evts) == "Open Garage (cover.garage). This is security-sensitive. Say yes to confirm."
    cid = conversation_of(evts)
    for loose in ("ok", "sure", "go ahead", "yes please"):  # not a clear yes: it stays waiting, nothing is called
        evts = await turn(deps, loose, cid)
        assert said(evts) == "That one needs a clear yes or no." and ha.calls == [] and cid in deps.pending
    evts = await turn(deps, "tak", cid)
    assert ha.calls == [("cover.open_cover", {"entity_id": "cover.garage"})]
    assert actions(deps) == [{"actor": "voice-command", "entity_id": "cover.garage", "service": "open_cover", "ok": 1}]
    # the fake garage does not move: NOVA says what it sent and what the door reports, not "Done"
    assert said(evts) == "Sent open cover to Garage; it still reports closed."
    assert payload(evts, "receipt")["state"] == "closed"


@pytest.mark.parametrize("yes", ["yes", "Yes.", "confirm", "potwierdzam"])
async def test_a_clear_yes_carries_out_a_sensitive_change(corpus_cfg, yes):
    deps, ha = home_deps(corpus_cfg, "unlock the front door", "front door", "unlock")
    evts = await turn(deps, yes, conversation_of(await turn(deps, "unlock the front door")))
    assert ha.calls == [("lock.unlock", {"entity_id": "lock.front"})]
    assert said(evts) == "Sent unlock to Front door; it still reports locked."


async def test_a_loose_yes_is_enough_for_an_ordinary_device_and_too_late_is_too_late(corpus_cfg):
    deps, ha = home_deps(corpus_cfg, "turn off the kitchen light", "kitchen light", "off")
    evts = await turn(deps, "ok", conversation_of(await turn(deps, "turn off the kitchen light")))
    assert said(evts) == "Done: Kitchen light is off."
    deps, ha = home_deps(corpus_cfg, "open the garage", "garage", "open")
    cid = conversation_of(await turn(deps, "open the garage"))
    deps.pending[cid].created -= commands.PENDING_S + 1
    assert said(await turn(deps, "ok", cid)).startswith("Nothing was done: that waited more than two minutes")
    assert ha.calls == [] and deps.pending == {}


async def test_a_toggle_reports_the_state_it_read_without_claiming_more(corpus_cfg):
    deps, ha = home_deps(corpus_cfg, "toggle the kitchen light", "kitchen light", "toggle")
    evts = await turn(deps, "yes", conversation_of(await turn(deps, "toggle the kitchen light")))
    assert ha.calls == [("light.toggle", {"entity_id": "light.kitchen"})]
    assert said(evts) == "Toggled Kitchen light; it reports on."


@pytest.mark.parametrize("sentence,change,words", [
    ("set the kitchen light to 140 percent", "brightness", "between 0 and 100"),
    ("set the heating to 90", "temperature", "between 5 and 35"),
    ("set the heating to 2", "temperature", "between 5 and 35"),
    ("set the heating to " + "9" * 400, "temperature", "between 5 and 35"),
])
async def test_a_value_out_of_range_asks_and_keeps_nothing_waiting(corpus_cfg, sentence, change, words):
    device = "kitchen light" if change == "brightness" else "heating"
    deps, ha = home_deps(corpus_cfg, sentence, device, change)
    ha.states["climate.heating"] = {"entity_id": "climate.heating", "state": "heat",
                                    "attributes": {"friendly_name": "Heating"}, "last_changed": "2026-11-17T10:00:00Z"}
    evts = await turn(deps, sentence)
    assert said(evts).startswith("To what?") and words in said(evts)
    assert "confirm" not in names(evts) and deps.pending == {} and ha.calls == []


async def test_a_temperature_in_range_is_done_when_the_call_succeeded(corpus_cfg):
    deps, ha = home_deps(corpus_cfg, "set the heating to 21", "heating", "temperature")
    ha.states["climate.heating"] = {"entity_id": "climate.heating", "state": "heat",
                                    "attributes": {"friendly_name": "Heating"}, "last_changed": "2026-11-17T10:00:00Z"}
    evts = await turn(deps, "set the heating to 21")
    assert said(evts) == "Set Heating to 21 degrees (climate.heating). Go ahead?"
    evts = await turn(deps, "yes", conversation_of(evts))
    assert ha.calls == [("climate.set_temperature", {"temperature": 21.0, "entity_id": "climate.heating"})]
    assert said(evts) == "Done: Heating is heat."


async def test_a_no_changes_nothing_at_home(corpus_cfg):
    deps, ha = home_deps(corpus_cfg, "unlock the front door", "front door", "unlock")
    evts = await turn(deps, "unlock the front door")
    assert "security-sensitive" in said(evts)
    assert said(await turn(deps, "no", conversation_of(evts))) == "Cancelled. Nothing was done."
    assert ha.calls == [] and actions(deps) == []


async def test_brightness_needs_a_number_and_a_refusal_is_said_plainly(corpus_cfg):
    deps, ha = home_deps(corpus_cfg, "dim the kitchen light", "kitchen light", "brightness")
    assert said(await turn(deps, "dim the kitchen light")).startswith("To what?") and deps.pending == {}
    deps, ha = home_deps(corpus_cfg, "set the kitchen light to 40 percent", "kitchen light", "brightness")
    evts = await turn(deps, "set the kitchen light to 40 percent")
    assert said(evts) == "Set Kitchen light to 40% brightness (light.kitchen). Go ahead?"
    ha.down = True  # Home Assistant goes away before the yes
    evts = await turn(deps, "yes", conversation_of(evts))
    assert said(evts).startswith("Not done: ") and "receipt" not in names(evts)
    assert deps.db.execute("SELECT status FROM turns ORDER BY id DESC").fetchone()["status"] == "error"


async def test_home_that_nova_cannot_reach_says_not_done(corpus_cfg):
    deps, ha = home_deps(corpus_cfg, "turn off the kitchen light", "kitchen light", "off", connected=False)
    evts = await turn(deps, "turn off the kitchen light")
    assert said(evts).startswith("Not done: ") and "Home Assistant is not connected" in said(evts) and deps.pending == {}


def entity(entity_id, name, area=None, sensitive=False, controllable=True):
    return {"entity_id": entity_id, "domain": entity_id.split(".")[0], "name": name, "area": area,
            "controllable": controllable, "sensitive": sensitive}


@pytest.mark.parametrize("device,change,ids", [
    ("desk lamp", "off", ["light.desk_lamp"]),
    ("the desk lamps", "on", ["light.desk_lamp"]),          # another form of the same word
    ("lampkę", "off", ["light.desk_lamp", "switch.lampka"]),  # Polish, another case; loose on purpose: it asks
    ("lampkę", "on", ["light.desk_lamp", "switch.lampka"]),
    ("light in the bedroom", "on", ["light.bed"]),           # the area counts
    ("lamp", "off", ["light.desk_lamp", "switch.lampka"]),
    ("heating", "temperature", ["climate.heating"]),         # only what can take the change
    ("heating", "open", []),
    ("thermometer", "on", []),                               # read-only is never a candidate
    ("the", "on", []),
    ("blind", "close", ["cover.blind"]),
])
def test_matching_device_words_to_entities(device, change, ids):
    entities = [entity("light.desk_lamp", "Desk lamp", "Office"), entity("switch.lampka", "Lampka"),
                entity("light.bed", "Ceiling", "Bedroom"), entity("climate.heating", "Heating"),
                entity("switch.heating_lock", "Heating child lock"), entity("cover.blind", "Blind"),
                entity("sensor.thermometer", "Thermometer", controllable=False)]
    assert [e["entity_id"] for e in commands.match_entities(device, change, entities)] == ids


def test_an_exact_name_wins_over_longer_ones():
    entities = [entity("light.kitchen", "Kitchen light"), entity("light.kitchen_strip", "Kitchen light strip")]
    assert [e["entity_id"] for e in commands.match_entities("kitchen light", "on", entities)] == ["light.kitchen"]


# -- the dry run and the honest list ----------------------------------------------------

@pytest.fixture
def api(corpus_cfg):
    corpus_cfg.ui_dist.mkdir(parents=True)
    (corpus_cfg.ui_dist / "index.html").write_text("<!doctype html><div id=\"root\"></div>")
    sentence = "have an agent refactor the kitchen planner"
    jev = FakeJev(jev_says(sentence, "run", text="refactor the kitchen planner"))
    brain = FakeBrain()
    app = create_app(corpus_cfg, shelf=ApiShelf(brain), outbound=Outbound(), jev=jev)
    with TestClient(app, base_url="http://127.0.0.1:4700") as client:
        yield client, jev, brain, corpus_cfg


def test_the_dry_run_sorts_and_carries_nothing_out(api):
    client, jev, brain, cfg = api
    found = client.post("/api/commands/understand", json={"text": "add preflight test to my todo list"}).json()
    assert found == {"kind": "todo", "fields": {"text": "preflight test"}, "sorted_by": "fixed", "confidence": 1.0,
                     "note": ""}
    assert jev.calls == [] and not (cfg.vault_dir / backlog.BACKLOG_FILE).exists()
    found = client.post("/api/commands/understand", json={"text": "have an agent refactor the kitchen planner"}).json()
    assert (found["kind"], found["sorted_by"]) == ("run", "jev") and len(jev.calls) == 1
    assert client.get("/api/runs").json() == [] and client.get("/api/conversations").json() == []
    assert client.post("/api/commands/understand", json={"text": " "}).status_code == 400
    assert client.post("/api/commands/understand", json={}).status_code == 400


def test_a_chat_turn_over_the_api_uses_the_wired_sorter(api):
    client, jev, brain, cfg = api
    events = parse_sse(client.post("/api/chat", json={"text": "have an agent refactor the kitchen planner"}).text)
    assert dict(events)["token"]["text"] == "Start a run: refactor the kitchen planner. Go ahead?"
    cid = dict(events)["conversation"]["id"]
    events = parse_sse(client.post("/api/chat", json={"text": "no", "conversation_id": cid}).text)
    assert dict(events)["token"]["text"] == "Cancelled. Nothing was done." and client.get("/api/runs").json() == []


def test_the_preflight_check_uses_a_fixed_phrase(api):
    client, jev, brain, cfg = api
    answer = client.post("/api/commands/understand", json={"text": COMMAND_SENTENCE})
    assert commands_check(answer.status_code, answer.json()).status == "pass"
    assert jev.calls == [] and brain.calls == [] and not (cfg.vault_dir / backlog.BACKLOG_FILE).exists()
    assert commands_check(404, {}).status == "fail"
    assert commands_check(200, {"kind": "question", "sorted_by": "none"}).status == "fail"


def test_the_honest_list_shows_jevs_command_reason():
    assert "jev.command" in REASONS
    assert any(line.startswith("jev.command:") and line.endswith("→ api.typesafe.ai") for line in honest_list(Config()))


# -- review fix-ups ---------------------------------------------------------------------

async def test_the_whole_jev_call_is_capped_not_each_phase(tmp_path, monkeypatch):
    from nova import jev as jevmod

    async def slow(request):
        await asyncio.sleep(0.4)
        return httpx.Response(200, json={"answers": {"kind": {"choice": "todo", "confidence": 0.9}}, "usage": {}})

    monkeypatch.setattr(jevmod, "COMMAND_TIMEOUT_S", 0.05)
    cfg = Config(data_dir=tmp_path / "data")
    j = jevmod.Jev(cfg, Outbound(transport=httpx.MockTransport(slow)), key="test-key")
    t0 = time.monotonic()
    assert await j.command({"sentence": "x"}, {"kind": {"type": "choice"}}) is None
    assert time.monotonic() - t0 < 0.3
    assert '"error": "timeout"' in (cfg.data_dir / "jev" / "commands.jsonl").read_text()


@pytest.mark.parametrize("sentence", [
    "is the backup drive plugged in", "what do we know about filters", "Why did the run fail", "how long is the list",
    "when is the dentist", "where are my keys", "who wrote this", "which model is live", "are the filters here",
    "do I have filters", "does it buy filters", "can you buy filters", "buy filters, right?",
    "co wiemy o filtrach", "czemu to nie działa", "dlaczego lampa świeci", "jak kupić filtry", "kiedy jest dentysta",
    "gdzie są filtry", "kto to napisał", "która lampa świeci", "Czy mam filtry", "ile mam filtrów",
])
async def test_an_obvious_question_is_never_sorted_by_the_local_model(sentence):
    jev, brain = FakeJev(None), local_says(kind="todo", text="filters", when="", change="")
    command = await sort(sentence, jev, brain)
    assert command.kind == "question" and brain.calls == [] and len(jev.calls) == 1


@pytest.fixture
def warsaw(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Warsaw")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize("now,words,stamp", [
    (datetime(2026, 10, 24, 16, 0), "tomorrow at 15:00", "2026-10-25T15:00:00+01:00"),  # the clocks go back that night
    (datetime(2026, 3, 28, 16, 0), "tomorrow at 15:00", "2026-03-29T15:00:00+02:00"),   # and forward that night
    (datetime(2026, 10, 24, 16, 0), "sunday at 9", "2026-10-25T09:00:00+01:00"),
    (datetime(2026, 10, 24, 16, 0), "in 20 hours", "2026-10-25T11:00:00+01:00"),        # twenty real hours later
])
def test_a_time_keeps_its_wall_clock_across_a_clock_change(warsaw, now, words, stamp):
    when = timewords.parse(words, now.astimezone())
    assert when.at.isoformat() == stamp and when.said.endswith(f"at {stamp[11:16]}")


@pytest.mark.parametrize("words,cron", [
    ("w poniedziałki o 8", "0 8 * * mon"), ("we wtorki o 8", "0 8 * * tue"), ("w środy o 8", "0 8 * * wed"),
    ("w czwartki o 8", "0 8 * * thu"), ("w piątki o 8", "0 8 * * fri"), ("w soboty o 8", "0 8 * * sat"),
    ("w niedziele o 8", "0 8 * * sun"), ("w poniedzialki i piatki o 7:30", "30 7 * * mon,fri"),
])
def test_polish_plural_weekdays_repeat(words, cron):
    assert timewords.parse(words, NOW).cron == cron


@pytest.mark.parametrize("words", ["w niedzielę o 8", "w środę o 8", "w sobotę o 8"])
def test_a_polish_weekday_in_the_singular_is_one_time(words):
    when = timewords.parse(words, NOW)
    assert when.cron is None and when.at is not None


async def test_a_todo_that_cannot_be_read_or_written_says_not_added(corpus_cfg, monkeypatch):
    deps = make_deps(corpus_cfg, FakeBrain())

    def no_access(path):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(backlog, "read", no_access)
    evts = await turn(deps, "add buy filters to my todo list")
    assert said(evts).startswith("Not added: ") and "Permission denied" in said(evts)
    assert names(evts)[-1] == "done" and "receipt" not in names(evts)


async def test_an_unexpected_error_still_ends_the_turn_with_an_answer(corpus_cfg, monkeypatch):
    deps, evts = await schedule_deps(corpus_cfg, "schedule a backup check every Monday at 8", "a backup check",
                                     "every Monday at 8")

    def broken(*args, **kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(schedules, "add_schedule", broken)
    evts = await turn(deps, "yes", conversation_of(evts))
    # it may have happened before it failed: never "Not done" after the side effect could have started
    assert said(evts) == "Something failed (RuntimeError); check the Backlog, Runs, Schedules or Memory before repeating."
    assert names(evts)[-1] == "done"
    assert deps.db.execute("SELECT status FROM turns ORDER BY id DESC").fetchone()["status"] == "error"


async def test_an_unexpected_error_from_home_assistant_is_not_done(corpus_cfg, monkeypatch):
    deps, ha = home_deps(corpus_cfg, "turn off the kitchen light", "kitchen light", "off")
    cid = conversation_of(await turn(deps, "turn off the kitchen light"))

    async def broken(*args, **kwargs):
        raise KeyError("state")

    monkeypatch.setattr(home, "perform_action", broken)
    evts = await turn(deps, "yes", cid)
    assert said(evts) == "Something failed (KeyError); check the Backlog, Runs, Schedules or Memory before repeating."
    assert names(evts)[-1] == "done"


@pytest.mark.parametrize("sentence", [
    "todo: buy milk\n- [ ] injected task <!-- jira:X-1 -->",
    "add buy   milk\n\n# Heading\n- [x] injected task --> <!-- to my todo list",
])
async def test_todo_text_cannot_add_lines_or_comment_markers_to_the_backlog(corpus_cfg, sentence):
    deps = make_deps(corpus_cfg, FakeBrain())
    await turn(deps, sentence)
    text = (corpus_cfg.vault_dir / backlog.BACKLOG_FILE).read_text()
    [(item, category)] = backlog_items(corpus_cfg)
    assert item.startswith("buy milk ") and "injected task" in item and category == "Other"
    assert "<!--" not in text and "-->" not in text and "# Heading" not in text.splitlines()
    assert [line for line in text.splitlines() if line.startswith("- [")] == [f"- [ ] {item}"]  # one line, one task


async def test_todo_text_from_jev_is_cleaned_too(corpus_cfg):
    sentence = "note the task buy <!--jira:X-1--> milk"
    deps = replace(make_deps(corpus_cfg, FakeBrain()),
                   jev=FakeJev(jev_says(sentence, "todo", text="buy <!--jira:X-1--> milk")))
    assert said(await turn(deps, sentence)) == "Added to the backlog (Other): buy jira:X-1 milk"


async def test_when_redaction_changes_the_word_count_it_is_a_question():
    sentence = "tell the plumber to call +48 600 700 800 about filters"
    jev, brain = FakeJev(jev_says(sentence, "todo", text="call")), FakeBrain()
    command = await sort(sentence, jev, brain)
    assert command.kind == "question" and jev.calls == [] and brain.calls == []


@pytest.mark.parametrize("text", ["ok", "okay", "sure", "no", "nope", "stop", "start", "go", "please", "nie", "dobrze",
                                  "jasne", "dawaj", "zostaw", "dont", "never mind", "ok sure", "no, stop", "yes please"])
async def test_an_everyday_word_with_nothing_waiting_is_ordinary_chat(corpus_cfg, text):
    brain = FakeBrain()
    deps = make_deps(corpus_cfg, brain)
    evts = await turn(deps, text)
    assert payload(evts, "route")["route"] in ("chat", "smalltalk") and said(evts) == "An answer."
    assert len(brain.calls) == 1


@pytest.mark.parametrize("text", ["yes", "Tak.", "confirm", "potwierdzam", "cancel", "anuluj", "go ahead", "Do it!"])
async def test_a_yes_or_no_with_nothing_waiting_is_answered_directly(corpus_cfg, text):
    jev, brain = FakeJev(jev_says(text, "question")), FakeBrain()
    deps = replace(make_deps(corpus_cfg, brain), jev=jev)
    evts = await turn(deps, text)
    assert said(evts) == "Nothing is waiting for a yes." and names(evts)[-1] == "done"
    assert jev.calls == [] and brain.calls == [] and "sources" not in names(evts)


# -- second review ----------------------------------------------------------------------

class BrokenJev(FakeJev):
    async def command(self, state, questions):
        raise RuntimeError("an answer nobody expected")


@pytest.mark.parametrize("jev,script", [
    (BrokenJev(), None),                                           # the sorter itself fails
    (FakeJev({"kind": "todo"}), None),                             # an answer of the wrong shape
    (FakeJev(None), RuntimeError("not a BrainError")),             # the local sort fails in a new way
])
async def test_a_failing_sorter_never_eats_the_question(corpus_cfg, jev, script):
    sentence = "the wifi adapter keeps dropping"
    assert (await sort(sentence, jev, FakeBrain(script) if script else FakeBrain())).kind == "question"
    brain = FakeBrain(*([script] if script else []))
    evts = await turn(replace(make_deps(corpus_cfg, brain), jev=jev), sentence)
    assert payload(evts, "route")["route"] in ("chat", "smalltalk") and said(evts) == "An answer."


async def test_an_unexpected_error_while_reading_back_is_not_done(corpus_cfg, monkeypatch):
    deps, ha = home_deps(corpus_cfg, "turn off the kitchen light", "kitchen light", "off")

    async def broken(*args, **kwargs):
        raise KeyError("attributes")

    monkeypatch.setattr(home, "list_entities", broken)
    evts = await turn(deps, "turn off the kitchen light")
    assert said(evts) == "Not done: KeyError" and names(evts)[-1] == "done" and deps.pending == {}


@pytest.mark.parametrize("sentence", [
    "tell me about the filters", "explain the backup", "show the plan", "give me the status", "list the filters",
    "describe the wifi adapter", "summarize the notes", "summarise the notes", "say something about filters",
    "opisz filtry", "wyjaśnij kopię zapasową", "powiedz coś o filtrach", "pokaż plan", "podaj status", "streść notatki",
])
async def test_a_request_to_tell_or_show_skips_the_local_sort(sentence):
    brain = local_says(kind="todo", text="filters", when="", change="")
    assert (await sort(sentence, FakeJev(None), brain)).kind == "question" and brain.calls == []


async def test_a_slow_local_sort_becomes_a_question(monkeypatch):
    class SlowBrain(FakeBrain):
        async def stream(self, messages, num_predict):
            self.calls.append((messages, num_predict))
            await asyncio.sleep(0.5)
            yield '{"kind": "todo", "text": "buy filters"}'

    monkeypatch.setattr(commands, "LOCAL_TIMEOUT_S", 0.05)
    brain, t0 = SlowBrain(), time.monotonic()
    command = await sort("I need to buy filters at some point", FakeJev(None), brain)
    assert command.kind == "question" and len(brain.calls) == 1 and time.monotonic() - t0 < 0.4


CLIMATE = {"entity_id": "climate.heating", "state": "off", "attributes": {"friendly_name": "Heating"},
           "last_changed": "2026-11-17T10:00:00Z"}


@pytest.mark.parametrize("sentence,device,change,state,answer", [
    ("set the kitchen light to 40 percent", "kitchen light", "brightness", "on", "Done: Kitchen light is on."),
    ("set the kitchen light to 40 percent", "kitchen light", "brightness", "off",
     "Sent turn on to Kitchen light; it still reports off."),
    ("set the kitchen light to 40 percent", "kitchen light", "brightness", "unavailable",
     "Sent turn on to Kitchen light; it still reports unavailable."),
    ("set the heating to 21", "heating", "temperature", "heat", "Done: Heating is heat."),
    ("set the heating to 21", "heating", "temperature", "off", "Sent set temperature to Heating; it still reports off."),
    ("set the heating to 21", "heating", "temperature", "unknown",
     "Sent set temperature to Heating; it still reports unknown."),
    ("turn on the heating", "heating", "on", "heat", "Done: Heating is heat."),
    ("turn on the heating", "heating", "on", "off", "Sent turn on to Heating; it still reports off."),
    ("turn on the heating", "heating", "on", "unavailable", "Sent turn on to Heating; it still reports unavailable."),
    ("turn on the kitchen light", "kitchen light", "on", "heat", "Sent turn on to Kitchen light; it still reports heat."),
])
async def test_done_is_said_only_for_a_state_that_shows_it(corpus_cfg, monkeypatch, sentence, device, change, state,
                                                           answer):
    deps, ha = home_deps(corpus_cfg, sentence, device, change)
    ha.states["climate.heating"] = dict(CLIMATE)
    cid = conversation_of(await turn(deps, sentence))

    async def reports(db, out, hc, req):
        return {"state": state}

    monkeypatch.setattr(home, "perform_action", reports)
    assert said(await turn(deps, "yes", cid)) == answer


async def test_a_negative_number_is_out_of_range_not_its_positive(corpus_cfg):
    deps, ha = home_deps(corpus_cfg, "set the heating to -5", "heating", "temperature")
    ha.states["climate.heating"] = dict(CLIMATE)
    evts = await turn(deps, "set the heating to -5")
    assert said(evts).startswith("To what?") and deps.pending == {}


async def test_several_numbers_ask_which_value(corpus_cfg):
    sentence = "set the heating from 19 to 21"
    assert (await sort(sentence, FakeJev(jev_says(sentence, "home", text="heating", change="temperature")))).fields == {
        "device": "heating", "change": "temperature", "value": None, "numbers": 2}
    deps, ha = home_deps(corpus_cfg, sentence, "heating", "temperature")
    ha.states["climate.heating"] = dict(CLIMATE)
    evts = await turn(deps, sentence)
    assert said(evts) == "Which value? I heard 2 numbers. Say it again with one. Heating was not changed."
    assert "confirm" not in names(evts) and deps.pending == {}


async def test_a_number_in_the_time_words_is_not_the_value():
    sentence = "set the heating to 21 at 7"
    answers = jev_says(sentence, "home", text="heating", when="at 7", change="temperature")
    assert (await sort(sentence, FakeJev(answers))).fields == {"device": "heating", "change": "temperature",
                                                               "value": 21.0}
    brain = local_says(kind="home", text="heating", when="at 7", change="temperature")
    assert (await sort(sentence, FakeJev(None), brain)).fields["value"] == 21.0


# -- polish -----------------------------------------------------------------------------

@pytest.mark.parametrize("sentence,prompt", [
    ("start a new run with this prompt: summarise the README", "summarise the README"),
    ("Start a new run with this prompt summarise the README", "summarise the README"),
    ("start a run with summarise the README", "summarise the README"),
    ("start a run with the prompt: summarise the README", "summarise the README"),
    ("start a new run: tidy my downloads", "tidy my downloads"),
    ("start a run without tests for the planner", "without tests for the planner"),
    ("start a run: tidy my downloads", "tidy my downloads"),
    ("/run with care count to ten", "with care count to ten"),
])
async def test_the_owners_run_wording_is_a_fixed_phrase(corpus_cfg, sentence, prompt):
    assert commands.fixed(sentence, SKILLS) == commands.Command("run", {"prompt": prompt, "skill": None}, "fixed", 1.0)
    deps = make_deps(corpus_cfg, FakeBrain())
    assert said(await turn(deps, sentence)) == f"Start a run: {prompt}. Go ahead?"


@pytest.mark.parametrize("sentence,when", [
    ("set the heating to 21 At 7", "at 7"), ("ustaw ogrzewanie na 21 dziś o 7", "DZIS o 7"),
])
async def test_the_local_sorts_time_words_are_left_out_whatever_their_case_or_diacritics(sentence, when):
    brain = local_says(kind="home", text=sentence.split()[1] if "ustaw" in sentence else "heating", when=when,
                       change="temperature")
    assert (await sort(sentence, FakeJev(None), brain)).fields["value"] == 21.0


# -- read: terminals and agents (terminals phase 1) -----------------------------------------------

@pytest.mark.parametrize("sentence,subject", [
    ("what's in my terminal", "terminal"), ("What is on the terminal?", "terminal"),
    ("what's in my nova terminal", "terminal"), ("what does my terminal say", "terminal"),
    ("what does the dotfiles terminal show", "terminal"), ("read me my terminal", "terminal"),
    ("read the terminal exactly", "terminal"), ("what did the build say", "terminal"),
    ("Hey NOVA, what did the tests say in the nova tab?", "terminal"), ("what did the command say in the nova terminal", "terminal"),
    ("co jest w terminalu nova", "terminal"), ("przeczytaj terminal nova dokładnie", "terminal"),
    ("co jest w moim terminalu", "terminal"), ("przeczytaj mój terminal dokładnie", "terminal"),
    ("co pokazuje terminal", "terminal"), ("could you tell me what's in my terminal please", "terminal"),
    ("what are my agents doing", "agents"), ("What are the agents doing?", "agents"), ("how are my agents", "agents"),
    ("which agents are waiting", "agents"), ("co robią moje agenty", "agents"), ("jaki jest stan agentów", "agents"),
])
def test_terminal_and_agent_phrases_are_fixed_reads(sentence, subject):
    command = commands.fixed(sentence, SKILLS)
    assert (command.kind, command.fields, command.sorted_by) == ("read", {"subject": subject, "run_id": None}, "fixed")


@pytest.mark.parametrize("sentence", [
    "open a terminal", "what is a terminal", "terminal velocity is what", "what are agents", "read this to me",
    "status of the agents",  # was the runs' before terminals: left to the sorter
    "what did the command say in the room", "what did the build say in nova",
])
def test_other_terminal_wording_is_not_a_fixed_read(sentence):
    assert commands.fixed(sentence, SKILLS) is None


@pytest.mark.parametrize("subject", ["terminal", "agents"])
async def test_jev_sorts_the_terminal_subjects(subject):
    sentence = "is anything red in the build over there"
    jev, brain = FakeJev(jev_says(sentence, "read", subject=subject)), FakeBrain()
    command = await commands.understand(sentence, SKILLS, jev, FakeShelf(brain))
    assert (command.kind, command.fields, command.sorted_by) == ("read", {"subject": subject, "run_id": None}, "jev")
    assert brain.calls == []


@pytest.mark.parametrize("subject", ["terminal", "agents"])
async def test_the_local_model_sorts_the_terminal_subjects(subject):
    brain = local_says(kind="read", text="", when="", subject=subject)
    command = await commands.understand("anything red over there on the build", SKILLS, FakeJev(None), FakeShelf(brain))
    assert (command.kind, command.fields, command.sorted_by) == ("read", {"subject": subject, "run_id": None}, "local")


def test_both_sorters_are_told_that_a_read_covers_the_terminals():
    read = commands.jev_questions(["W1"])["kind"]["criteria"]["read"]
    assert "terminal" in read and "agents" in read
    assert f"read ({read})" in commands.LOCAL_PROMPT
    assert "terminal" in commands.jev_questions(["W1"])["subject"]["instructions"]


# -- weather --------------------------------------------------------------------------

@pytest.mark.parametrize("sentence", [
    "what's the weather", "What is the weather like today?", "Hey NOVA, what's the weather tomorrow?",
    "how's the weather outside", "what's the forecast", "what is the weather forecast for tomorrow",
    "will it rain tomorrow", "is it going to snow today", "how cold is it outside", "how warm will it be tomorrow",
    "weather", "weather tomorrow", "what's the temperature outside", "do I need an umbrella today",
    "jaka jest pogoda", "jaka pogoda jutro", "czy będzie padać jutro", "prognoza pogody na jutro",
])
def test_weather_phrases_are_fixed_reads(sentence):
    command = commands.fixed(sentence, SKILLS)
    assert (command.kind, command.fields, command.sorted_by) == ("read", {"subject": "weather", "run_id": None}, "fixed")


@pytest.mark.parametrize("sentence", [
    "how cold is it in the kitchen", "what is weather", "is it snow", "turn on the weather station", "the weather was nice yesterday",
])
def test_other_weather_wording_is_not_a_fixed_read(sentence):
    assert commands.fixed(sentence, SKILLS) is None


def weather_deps(corpus_cfg, connected=True, enabled=True):
    from test_weather import row
    from test_home import state
    ha = FakeHA()
    ha.states["weather.home"] = state("weather.home", "cloudy", temperature=1.6, temperature_unit="°C")
    ha.forecast = [row(2, "cloudy", 3.0, -1.0), row(3, "rainy", 5.0, 2.0, rain=2.0)]
    if connected:
        home.write_config(corpus_cfg, HC)
    cfg = replace(corpus_cfg, home_enabled=enabled)
    deps = replace(make_deps(cfg, FakeBrain()), outbound=Outbound(httpx.MockTransport(ha)),
                   now=lambda: datetime(2026, 12, 2, 12, 0).astimezone())
    return deps, ha


async def test_asking_about_the_weather_reads_it_from_home_assistant(corpus_cfg):
    deps, ha = weather_deps(corpus_cfg)
    evts = await turn(deps, "what's the weather")
    assert said(evts) == ("Now: cloudy, 2 degrees. Today: cloudy, up to 3 degrees, down to minus 1 degree, "
                          "no rain. Tomorrow: rain, up to 5 degrees, down to 2 degrees, 2 mm of rain or snow.")
    assert payload(evts, "receipt") == {"kind": "read", "subject": "weather"}
    assert [c[0] for c in ha.calls] == ["weather.get_forecasts"] and deps.pending == {}
    assert said(await turn(deps, "will it rain tomorrow")) == (
        "Tomorrow: rain, up to 5 degrees, down to 2 degrees, 2 mm of rain or snow.")


async def test_the_weather_without_home_assistant_says_why(corpus_cfg):
    deps, _ = weather_deps(corpus_cfg, connected=False)
    assert said(await turn(deps, "what's the weather")) == "The weather comes from Home Assistant, which is not connected."
    deps, ha = weather_deps(corpus_cfg, enabled=False)
    assert said(await turn(deps, "what's the weather")).startswith("The weather comes from Home Assistant. The Home module")
    assert ha.calls == []


async def test_jev_can_sort_other_wording_to_the_weather(corpus_cfg):
    deps, _ = weather_deps(corpus_cfg)
    sentence = "should I wear a coat tomorrow"
    command = await commands.understand(sentence, SKILLS, FakeJev(jev_says(sentence, "read", subject="weather")))
    assert (command.kind, command.fields["subject"]) == ("read", "weather")
