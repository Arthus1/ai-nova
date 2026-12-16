"""One conversational turn: route, retrieve, assemble the prompt, stream, record."""

from __future__ import annotations

import asyncio
import json
import math
import re
import sqlite3
import time
import unicodedata
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import runs
from .backends import pick_backend
from .brain import BrainError, BrainStats
from .config import Config
from .index import Hit, Index
from .memory import INTO_MEMORY, MemoryFailed
from .net import Outbound

REMEMBER_PREFIXES = ("remember that", "note to self", "don't let me forget", "dont let me forget")
RETRY_NUM_PREDICT = 900
TITLE_CHARS = 60

_NOW_REF = r"what(?:['’]s|\s+is|\s+you['’]re|\s+you\s+are)\s+(?:currently\s+)?playing\b"
_REMEMBER = re.compile(
    r"^\s*(?:(?:(?:(?:hey|ok|okay)\s+)?nova|hey\s+noah)\b[\s,:]*)?"
    r"(?:remember(?:\s*:|\s+that\b|\s+(?=(?:the\b(?!\s+(?:time|day|moment|night|week|year)\b)|this\b|my\b|our\b"
    r"|(?:last|previous)\s+(?:song|track|playlist|video|music)\b"
    rf"|{_NOW_REF})))|note to self\b|note that\b|keep in mind(?:\s+that)?\b"
    r"|save\s+(?=(?:this|that)(?:\s+(?:song|track|playlist|video|music))?\s*[.!]?\s*$)"
    rf"|(?:save|add)\s+(?=this\s+(?:song|track|playlist|video|music)\s+{INTO_MEMORY}\s*[.!]?\s*$)"
    r"|don['’]?t let me forget\b)[\s,:]*(.*)$",
    re.IGNORECASE | re.DOTALL,
)

Event = tuple[str, dict]

DEFAULT_SKILL_PROMPT = "Do what the skill describes."
# "start a new run with this prompt: …": the words before the prompt are not part of it
_START_RUN = re.compile(r"^\s*(?:start a (?:new )?run\b[\s,:]*(?:with(?: (?:this|the) prompt)?\b[\s,:]*)?|/run\s+)"
                        r"(?P<prompt>\S.*)$", re.IGNORECASE | re.DOTALL)
_RUN_SKILL = re.compile(r"^\s*run the (?P<skill>[\w.-]+) skill\b[\s,:]*(?P<prompt>.*)$", re.IGNORECASE | re.DOTALL)
_SLASH_SKILL = re.compile(r"^\s*/(?P<skill>[\w.-]+)(?:\s+(?P<prompt>.*))?$", re.DOTALL)


MEAL_SKILL = "kitchen-meals"
MEAL_NOTE = "Meal requests go to a run with the Lidl tools, so suggestions come from real recipes."
MEAL_BYPASS = "Start with chat: to ask the local chat instead."
_CHAT_PREFIX = re.compile(r"^\s*(?:chat:|/chat(?:\s|$))\s*(?P<rest>.*)$", re.IGNORECASE | re.DOTALL)
# Matched on lower-case text without diacritics (ł → l), so "kolację" and "kolacje" both count. A bare
# keyword is not enough ("lunch meeting with Tom", "przepis na sukces"): a message needs a food-request
# phrase, or a meal word together with a food/diet word or a when-to-cook phrase.
_FOOD = (r"(?:makaron\w*|ryz\w*|rice|zup\w*|soups?|kurczak\w*|chicken|tofu|warzyw\w*|wegetarian\w*|vegetarian"
         r"|wegansk\w*|vegan|mies(?:o|a|em|ie|n\w*)|ryb\w*|fish|cukini\w*|pasta|salad\w*|curry|cakes?|ciast\w*)\b")
_MEAL_WORD = (r"\b(?:obiad\w*|kolacj\w*|sniadani\w*|dani(?:e|a|u|em)|przepis\w*|dinners?|lunch\w*|breakfasts?"
              r"|recipes?|meals?)\b")
_DISH = r"(?:dani\w*|obiad\w*|kolacj\w*|sniadani\w*|lunch\w*|zup\w*|deser\w*|ciast\w*|przekask\w*|posil\w*|salat\w*)"
_MEALTIME = r"(?:obiad|kolacj|sniadani|lunch)"
_FOOD_REQUEST = re.compile("|".join([
    rf"\bco (?:\w+ )?na {_MEALTIME}",                       # co na obiad, co dziś na kolację
    r"\bco (?:\w+ )?(?:zjesc|zjemy)\b",                      # co zjeść, co dziś zjemy
    r"\bco (?:\w+ )?ugotowac\b",                             # co ugotować
    rf"\bco (?:\w+ )?zrobic na (?:{_MEALTIME}|dzis|jutro)",  # co zrobić na kolację
    rf"\bco (?:\w+ )?zrobic z (?:\w+ )?{_FOOD}",             # co zrobić z cukinii
    rf"\bcos (?:\w+ )?z (?:\w+ )?{_FOOD}",                    # coś z makaronem
    rf"\bprzepis\w* na (?:\w+ )?{_FOOD}",                     # przepis na zupę (not "na sukces")
    rf"\bpomysl\w* na (?:\w+ )?{_DISH}",                      # pomysł na zupę
    r"\bjadlospis", r"\bplan (?:posilkow|jedzenia)\b",
    r"\b(?:dinner|lunch|breakfast|meal|recipe)s? ideas?\b",
    r"\bsuggest\b.*\b(?:dinner|lunch|breakfast|meal|recipe)",
    r"\bwhat (?:should|can|could|shall) (?:i|we) (?:cook|make|eat|bake)\b",
    rf"\bi (?:want|would like|fancy|feel like) (?:some |a |an )?{_FOOD}",
    r"\bsomething to (?:bake|cook)\b",
]))
_MEAL_CONTEXT = re.compile(rf"\b{_FOOD}|\b(?:na dzis|na jutro|tonight|this week|na tydzien)\b")
_ABOUT_NOVA = re.compile(r"\bnova|\bkod|\bcode")


def _plain_lower(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.lower().replace("ł", "l"))
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def meal_intent(text: str) -> bool:
    """A request for meals or recipes (Polish or English), not a question about NOVA or its code."""
    plain = _plain_lower(text)
    if _ABOUT_NOVA.search(plain):
        return False
    if _FOOD_REQUEST.search(plain):
        return True
    return bool(re.search(_MEAL_WORD, plain)) and bool(_MEAL_CONTEXT.search(plain))


def run_request(text: str, skills: set[str]) -> tuple[str, str | None] | None:
    """(prompt, skill) when the wording asks for a run, else None.

    Only explicit wording counts: "start a run …", "/run …", "run the <skill> skill …",
    "/<skill> …" for a skill that exists. "How do I run a backup?" is a question.
    """
    match = _START_RUN.match(text)
    if match:
        return match.group("prompt").strip(), None
    for pattern in (_RUN_SKILL, _SLASH_SKILL):
        match = pattern.match(text)
        if match and match.group("skill") in skills:
            return (match.group("prompt") or "").strip() or DEFAULT_SKILL_PROMPT, match.group("skill")
    return None


def skill_names(db: sqlite3.Connection) -> set[str]:
    return {row["title"] for row in db.execute("SELECT title FROM nodes WHERE kind = 'skill'")}


@dataclass
class Deps:
    db: sqlite3.Connection
    cfg: Config
    index: Index
    shelf: object  # brain.Shelf, or anything with .get() returning a Brain
    outbound: Outbound
    remember: Callable[..., Awaitable[dict]]  # (text[, extra tags]) -> {"id", "node"}; raises MemoryFailed
    jev: object | None = None  # jev.Jev: sorts sentences into commands; None = fixed phrases only
    pending: dict = field(default_factory=dict)  # conversation id -> commands.Pending (waits for a yes)
    player: object | None = None  # player.Player; None = switched off ([player] enabled = false)
    herdr: object | None = None  # terminals.Herdr; None = no terminals
    now: Callable[[], datetime] = lambda: datetime.now().astimezone()  # the local clock; tests set it


def without_chat_prefix(text: str) -> str | None:
    """The text after a `chat:` or `/chat ` prefix (maybe empty), or None when there is no prefix."""
    bypass = _CHAT_PREFIX.match(text)
    return bypass.group("rest").strip() if bypass else None


def route(text: str) -> tuple[str, str]:
    """('remember', what to remember) for a capture phrase, ('meal', text) for a meal request,
    else ('chat', text). A `chat:` or `/chat ` prefix skips the meal check and is stripped."""
    rest = without_chat_prefix(text)
    if rest is not None:
        return "chat", rest
    match = _REMEMBER.match(text)
    if match and not text.rstrip().endswith("?"):
        return "remember", match.group(1).strip()
    if meal_intent(text):
        return "meal", text
    return "chat", text


def estimate_tokens(text: str) -> int:
    """A deliberately pessimistic estimate; the model's own count is recorded after the call."""
    return math.ceil(len(text) / 3)


def load_persona() -> str:
    return (Path(__file__).parent / "persona.md").read_text(encoding="utf-8").strip()


def _label(hit: Hit) -> str:
    # a fact's title is its own first words; naming it would make the model cite a fact as its own source
    if hit.kind == "fact":
        return "Memory fact:"
    if hit.kind == "skill":
        return f'Skill "{hit.title}":'
    return f'Note "{hit.title}":'


def clock_line(now: datetime) -> str:
    """What the model is told about the moment: "Now: Wednesday 25 November 2026, 19:02 CET"."""
    return f"Now: {now:%A} {now.day} {now:%B %Y, %H:%M %Z}".rstrip()


def _user_message(hits: list[Hit], question: str, now: datetime | None = None,
                  vault_dir: Path | None = None) -> str:
    clock = f"{clock_line(now)}\n\n" if now else ""
    if not hits:
        return clock + question
    blocks = []
    for hit in hits:
        lines = [_label(hit)]
        if hit.kind == "note" and hit.path:
            location = vault_dir / hit.path if vault_dir is not None else Path(hit.path)
            lines.append(f"File: {location}")
        lines.append(hit.excerpt)
        blocks.append("\n".join(lines))
    notes = "\n\n".join(blocks)
    return f"{clock}Notes:\n{notes}\n\nQuestion: {question}"


_SCAFFOLD = re.compile(r'Notes?:|Memory fact|Skills? "|Notes? "')
NOTHING_STORED = 'I have nothing stored about that yet. Say "remember that …" or add a note.'


def clean_smalltalk(answer: str) -> str:
    """A reply without notes never carries note labels (Notes:, Memory fact, Skill "…", Note "…"): a small model
    writing them is inventing notes, so the whole reply is replaced by a plain "nothing stored"."""
    return NOTHING_STORED if _SCAFFOLD.search(answer) else answer


def build_messages(persona: str, history: list[tuple[str, str]], hits: list[Hit],
                   question: str, budget: int, now: datetime | None = None,
                   vault_dir: Path | None = None) -> tuple[list[dict], list[Hit]]:
    """Persona first (identical every turn), then history, then the clock, notes and the question.

    To fit the budget, the lowest-ranked notes go first, then the oldest exchanges.
    `vault_dir` turns a note's vault-relative path into the full path of the file.
    """
    history = list(history)
    kept = list(hits)

    def assemble() -> list[dict]:
        messages = [{"role": "system", "content": persona}]
        for asked, answered in history:
            messages.append({"role": "user", "content": asked})
            messages.append({"role": "assistant", "content": answered})
        messages.append({"role": "user", "content": _user_message(kept, question, now, vault_dir)})
        return messages

    def size(messages: list[dict]) -> int:
        return sum(estimate_tokens(m["content"]) for m in messages)

    messages = assemble()
    while size(messages) > budget and (kept or history):
        if kept:
            kept.pop()
        else:
            history.pop(0)
        messages = assemble()
    return messages, kept


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ms(since: float) -> int:
    return int((time.perf_counter() - since) * 1000)


def _conversation(db: sqlite3.Connection, conversation_id: str | None, text: str) -> tuple[str, bool]:
    if conversation_id and db.execute(
        "SELECT 1 FROM conversations WHERE id = ?", (conversation_id,)
    ).fetchone():
        return conversation_id, False
    new_id = str(uuid.uuid4())
    now = _now()
    title = " ".join(text.split())
    if len(title) > TITLE_CHARS:
        title = title[: TITLE_CHARS - 1] + "…"
    db.execute(
        "INSERT INTO conversations(id, title, created_at, updated_at) VALUES (?,?,?,?)",
        (new_id, title, now, now),
    )
    db.commit()
    return new_id, True


CONVERSATION_SOURCES = ("you", "check")  # check: preflight's test questions


def deletable_conversations(db: sqlite3.Connection, waiting: set[str], scope: str | None = None,
                            ids: list[str] | None = None) -> tuple[list[str], list[dict]]:
    """The conversations a clean-up would delete, and the ones it keeps with why. `scope`: "automated" (preflight's)
    or "all"; else `ids`. `waiting`: conversations with a question waiting for a yes, which are kept."""
    if scope == "automated":
        found = [r[0] for r in db.execute("SELECT id FROM conversations WHERE source != 'you'")]
    elif scope == "all":
        found = [r[0] for r in db.execute("SELECT id FROM conversations")]
    else:
        found = []
        wanted = list(dict.fromkeys(ids or []))
        for at in range(0, len(wanted), 500):  # SQLite's limit on ? in one statement
            chunk = wanted[at:at + 500]
            found += [r[0] for r in db.execute(
                f"SELECT id FROM conversations WHERE id IN ({','.join('?' * len(chunk))})", chunk)]
    kept = [{"id": c, "why": "it is waiting for your yes"} for c in found if c in waiting]
    return [c for c in found if c not in waiting], kept


def delete_conversations(db: sqlite3.Connection, conversation_ids: list[str]) -> list[str]:
    """Delete these conversations and their turns; a run started from one keeps running, without the link."""
    done = []
    try:
        for at in range(0, len(conversation_ids), 500):
            chunk = conversation_ids[at:at + 500]
            marks = ",".join("?" * len(chunk))
            db.execute(f"DELETE FROM turns WHERE conversation_id IN ({marks})", chunk)
            db.execute(f"UPDATE runs SET conversation_id = NULL WHERE conversation_id IN ({marks})", chunk)
            done += [r[0] for r in db.execute(f"DELETE FROM conversations WHERE id IN ({marks}) RETURNING id", chunk)]
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return done


def _history(db: sqlite3.Connection, conversation_id: str, limit: int) -> list[tuple[str, str]]:
    rows = db.execute(
        "SELECT question, answer FROM turns WHERE conversation_id = ? AND status = 'ok' "
        "AND route IN ('chat', 'smalltalk') ORDER BY id DESC LIMIT ?",
        (conversation_id, limit),
    ).fetchall()
    return [(row["question"], row["answer"]) for row in reversed(rows)]


def previous_answer(db: sqlite3.Connection, conversation_id: str | None) -> tuple[str, str] | None:
    """(question, answer) of the turn right before this one, only when it was an ok chat answer."""
    row = db.execute("SELECT route, status, question, answer FROM turns WHERE conversation_id = ? "
                     "ORDER BY id DESC LIMIT 1", (conversation_id,)).fetchone() if conversation_id else None
    if row and row["status"] == "ok" and row["route"] in ("chat", "smalltalk"):
        return row["question"], row["answer"]
    return None


def _record(db: sqlite3.Connection, conversation_id: str, route_name: str, question: str,
            answer: str, sources: list[str], timings: dict, model: str | None, status: str) -> None:
    now = _now()
    db.execute(
        "INSERT INTO turns(conversation_id, route, question, answer, sources, timings, model, "
        "status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (conversation_id, route_name, question, answer, json.dumps(sources),
         json.dumps(timings), model, status, now),
    )
    db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conversation_id))
    db.commit()


async def start_run_turn(deps: Deps, conversation_id: str | None, text: str,
                         request: tuple[str, str | None] | None) -> AsyncIterator[Event]:
    """The Run button: queue the text as a run and answer with its id as the receipt."""
    prompt, skill = request or (text, None)
    conversation_id, created = _conversation(deps.db, conversation_id, text)
    if created:
        yield "conversation", {"id": conversation_id}
    yield "route", {"route": "run"}
    if not runs.runner_alive(deps.db):
        answer = f"Not started: {runs.RUNNER_DOWN}"
        yield "token", {"text": answer}
        _record(deps.db, conversation_id, "run", text, answer, [], {}, None, "error")
        yield "done", {}
        return
    run = runs.create_run(deps.db, prompt=prompt, skill=skill, conversation_id=conversation_id)
    backend = pick_backend(run, deps.cfg)
    answer = f"Started run {run.id} on {backend}."
    yield "receipt", {"kind": "run", "id": run.id, "backend": backend}
    yield "token", {"text": answer}
    _record(deps.db, conversation_id, "run", text, answer, [], {"run_id": run.id}, None, "ok")
    yield "done", {"run_id": run.id}


async def _command_turn(deps: Deps, conversation_id: str | None, text: str, outcome) -> AsyncIterator[Event]:
    """Answer with what a command did, or with its read-back (then it waits for a yes)."""
    conversation_id, created = _conversation(deps.db, conversation_id, text)
    if created:
        yield "conversation", {"id": conversation_id}
    yield "route", {"route": outcome.route}
    if outcome.pending:
        commands.keep_pending(deps.pending, conversation_id, outcome.pending)
    if outcome.confirm:
        yield "confirm", outcome.confirm
    yield "token", {"text": outcome.answer}
    if outcome.receipt:
        yield "receipt", outcome.receipt
    _record(deps.db, conversation_id, outcome.route, text, outcome.answer, [], outcome.done, None, outcome.status)
    yield "done", outcome.done


SCOPES = ("brain", "vault")


async def run_turn(deps: Deps, conversation_id: str | None, text: str,
                   run: bool = False, answer: bool = False, scope: str = "brain",
                   skill: str | None = None, voice: bool = False) -> AsyncIterator[Event]:
    """`voice`: the sentence was heard by Hands-free, not typed.
    `run`: the Run button. `answer`: the owner chose "Just answer" on a run confirmation.
    `scope`: "brain" searches AI Brain, memory and skills; "vault" also the rest of the vault.
    `skill`: with `run`, the skill a meal proposal showed (only MEAL_SKILL is taken from here)."""
    started = time.perf_counter()
    text = text.strip()
    skills = skill_names(deps.db)
    waiting = commands.take_pending(deps.pending, conversation_id)
    request = None if answer else run_request(text, skills)
    if run and request is None:
        # the Run button attaches no skill of its own: only Start on a meal proposal sends one
        request = (without_chat_prefix(text) or text, MEAL_SKILL if skill == MEAL_SKILL else None)
    if run:
        async for event in start_run_turn(deps, conversation_id, text, request):
            yield event
        return
    command = None
    if not answer:
        # typed wording is easier to trigger by accident than the Run button: a run is read back first
        command = await commands.decide(deps, conversation_id, text, waiting, skills, voice)
        if isinstance(command, commands.Outcome):
            async for event in _command_turn(deps, conversation_id, text, command):
                yield event
            return
    if command and command.kind == "meal" and deps.cfg.kitchen_enabled:  # Kitchen off: the sentence is chat
        # the local model has no recipe tools and would invent meals: propose a run with the Lidl tools
        yield "route", {"route": "confirm-run"}
        yield "confirm", {"prompt": text, "skill": MEAL_SKILL, "note": MEAL_NOTE, "bypass": MEAL_BYPASS}
        return
    conversation_id, created = _conversation(deps.db, conversation_id, text)
    if created:
        yield "conversation", {"id": conversation_id}

    kind, payload = route(text)
    if kind == "meal":  # "Just answer" on the meal proposal
        kind = "chat"
    elif kind == "chat":
        text = payload or text  # without a `chat:` prefix
    if command and command.kind == "remember":
        kind, payload = "remember", command.fields["text"]
    timings = {"retrieve_ms": 0, "first_token_ms": 0, "total_ms": 0, "prompt_tokens": 0,
               "output_tokens": 0, "model": None, "trimmed": 0}
    answer = ""
    sources: list[str] = []
    route_name = kind
    recorded = False

    def record(status: str) -> None:
        nonlocal recorded
        timings["total_ms"] = _ms(started)
        _record(deps.db, conversation_id, route_name, text, answer, sources, timings,
                timings["model"], status)
        recorded = True

    try:
        if kind == "remember":
            yield "route", {"route": "remember"}
            status = "ok"
            receipt = None
            commands.acting()
            outcome = await commands.remember_text(deps, conversation_id, payload, voice)
            answer, status, receipt = outcome.answer, outcome.status, outcome.receipt
            if receipt:
                sources = [receipt["node"]["id"]]
            timings["first_token_ms"] = _ms(started)
            yield "token", {"text": answer}
            if receipt:
                yield "receipt", {"kind": "memory", "id": receipt["id"], "node": receipt["node"]}
            record(status)
            yield "done", dict(timings)
            return

        if deps.index.stale():  # a note written since the last refresh must be findable (~40 ms)
            deps.index.refresh()
        hits = deps.index.search(text, scope=scope)
        timings["retrieve_ms"] = _ms(started)
        messages, kept = build_messages(
            load_persona(), _history(deps.db, conversation_id, deps.cfg.history_turns),
            hits, text, deps.cfg.prompt_budget, deps.now(), deps.cfg.vault_dir,
        )
        timings["trimmed"] = len(hits) - len(kept)
        sources = [hit.node_id for hit in kept]
        route_name = "chat" if kept else "smalltalk"
        yield "route", {"route": route_name}
        if kept:
            notes = []
            for hit in kept:
                if hit.kind != "note":
                    continue
                detail = deps.index.node(hit.node_id)
                notes.append({
                    "id": hit.node_id,
                    "title": hit.title,
                    "open_url": None if detail is None else detail["open_url"],
                })
            yield "sources", {"ids": sources, "scope": scope, "notes": notes}

        brain = deps.shelf.get()
        timings["model"] = brain.model
        try:
            for num_predict in (getattr(brain, "num_predict", 300), RETRY_NUM_PREDICT):
                stream = brain.stream(messages, num_predict)
                try:
                    async for item in stream:
                        if isinstance(item, BrainStats):
                            timings["prompt_tokens"] = item.prompt_tokens
                            timings["output_tokens"] = item.output_tokens
                            timings["model"] = item.model
                            continue
                        if not answer:
                            timings["first_token_ms"] = _ms(started)
                        answer += item
                        if kept:
                            yield "token", {"text": item}
                finally:
                    await stream.aclose()
                if answer.strip():
                    break
        except BrainError as exc:
            record("error")
            yield "error", {"message": str(exc)}
            return

        if not answer.strip():
            record("error")
            yield "error", {"message": "The model returned no text."}
            return
        if not kept:  # small talk is short: held back so invented note labels never reach the reader
            answer = clean_smalltalk(answer)
            yield "token", {"text": answer}
        record("ok")
        yield "done", dict(timings)
    except (GeneratorExit, asyncio.CancelledError):
        # the reader left mid-answer: keep what was written and say so
        if not recorded:
            record("cancelled")
        raise


from . import commands  # noqa: E402  (at the end: commands imports this module's phrases)
