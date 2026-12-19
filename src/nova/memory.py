"""The one door for new knowledge: facts are stored in and deleted from NOVA's memory store (memstore)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from . import memstore
from .config import Config
from .index import Index
from .net import Outbound

TAGS = ["nova"]


class MemoryFailed(Exception):
    """A fact could not be stored or deleted. The message is the plain reason."""


@dataclass
class Composed:
    """What a remember request turns into: the fact to store (with extra tags), or `ask`, a question to answer instead."""
    fact: str | None = None
    tags: list[str] = field(default_factory=list)
    ask: str | None = None


_NOW_PLAYING = re.compile(
    r"(?:(?:the\s+)?(?:link|url|address|title|name)\s+(?:to|of|for)\s+)?"  # "the link to the current playlist"
    r"(?:(?P<last>(?:the\s+)?(?:last|previous)\s+(?:song|track|playlist|video|music))"
    r"|what(?:['’]s|\s+is|\s+you['’]re|\s+you\s+are)\s+(?:currently\s+)?playing"
    r"|(?:the\s+)?(?:this|current|currently\s+play(?:ing|ed))\s+(?:song|track|playlist|video|music)"
    r"|(?:the\s+)?(?:song|track|playlist|video|music)\s+(?:(?:that\s+)?you(?:['’]re|\s+are)|that(?:['’]?s|\s+is)|which\s+is)"
    r"\s+(?:currently\s+)?play(?:ing|ed))(?:\s+(?:right\s+)?now)?\b", re.IGNORECASE)
# after the reference only the owner's own purpose counts ("this song for the party"); "this song is by X" is a fact
_PURPOSE = re.compile(r"^(?:for|as|because|since|to|so)\b|^[,:;-]", re.IGNORECASE)
# where to keep it, not what to keep: "… into your brain", "… to my favorites"
INTO_MEMORY = r"(?:in|into|to)\s+(?:(?:your|my|the)\s+)?(?:(?:ai\s+)?brain|memory|favou?rites)"
_INTO_MEMORY = re.compile(rf"^{INTO_MEMORY}$", re.IGNORECASE)
_LAST_ANSWER = {"", "that", "this", "it", "what you just said", "what you said", "your answer", "the answer"}
# words that name a thing without saying anything about it
_DETERMINERS = {"a", "an", "the", "this", "that", "these", "those", "my", "our", "your"}
_NOUNS = {"thing", "things", "stuff", "code", "playlist", "song", "track", "video", "music", "one"}
# words that only point at a thing: "link to the currently played playlist" says nothing once the music is over
_POINTERS = {"link", "url", "address", "title", "name", "to", "of", "for", "current", "currently", "playing", "played"}
_MEDIA = {"song", "track", "playlist", "video", "music"}
# with one of these in the sentence, a media noun means the one that plays ("that playlist URL", "this … playlist")
_POINTING = {"this", "that", "current", "currently", "playing", "played"}
_INTO_TAIL = re.compile(rf"\s+{INTO_MEMORY}$", re.IGNORECASE)
MAX_FACT = 500
NO_LAST = "Nothing has played yet, so I don't know which one you mean. Nothing was saved."
NO_PLAYER = "Nothing is playing right now, so I don't know which one you mean. Nothing was saved."
NO_ANSWER = "Remember what? There is no earlier answer in this conversation. Nothing was saved."


def _plain(text: str) -> str:
    return " ".join(text.lower().replace("’", "'").split())


def _words(text: str) -> list[str]:
    return [w for w in (w.strip(".,!?:;'\"") for w in _plain(text).split()) if w]


def _item(item: dict, today: date, rest: str = "") -> Composed:
    title = f'"{item["title"].replace(chr(34), chr(39))}" (playing on {today.isoformat()})'
    link = f" {item['url']}" if item.get("url") else ""
    return Composed((f"{title}: {rest}." if rest else f"Liked {title}.") + link, ["music"])


def _points_at_player(said: str, sentence: str, playing: dict | None, played: dict | None) -> bool | None:
    """True: `said` only names what plays ("playlist URL", "this currently played playlist", "road to nowhere
    playlist" while that plays). None: it does, and nothing plays. False: it is a fact of its own.
    `sentence` is everything the owner said: a sorter keeps only the thing to remember and drops "this", "that"."""
    words = _words(_INTO_TAIL.sub("", said.strip().rstrip(" \t.,!?:;")))
    if not words or words[-1] not in _MEDIA | {"link", "url", "address", "title", "name"} or not _MEDIA & set(words):
        return False  # not a bare name of some music: "this playlist is too slow" says something about it
    if not _POINTING & set(_words(sentence) + words):
        return False
    named = [w for w in words if w not in _DETERMINERS | _NOUNS | _POINTERS]
    item = playing or played
    if named and not (item and set(named) <= set(re.findall(r"[a-z0-9]+", item["title"].lower()))):
        return False  # other words than its title's: the owner's own description, stored as said
    return True if playing else None


def compose(text: str, *, playing: dict | None, last: tuple[str, str] | None, today: date,
            played: dict | None = None, sentence: str = "") -> Composed:
    """The fact a remember request means, in code: "what's playing" becomes the player's item (title and link),
    "the last playlist" the last one played (`played`), a bare "that" the last answer.
    Too little to remember (under 3 words, or only a noun) is a question, never a save."""
    said = text.strip()
    found = _NOW_PLAYING.match(said)
    rest = said[found.end():].strip().rstrip(" \t.,!?:;") if found else ""
    rest = "" if _INTO_MEMORY.match(rest) else rest
    if found and (not rest or _PURPOSE.match(rest)):
        item = played if found["last"] else playing
        if not item:
            return Composed(ask=NO_LAST if found["last"] else NO_PLAYER)
        return _item(item, today, rest.strip(" \t,.:;!-"))
    points = _points_at_player(said, sentence or said, playing, played)
    if points is not False:
        return _item(playing, today) if points else Composed(ask=NO_PLAYER)
    if _plain(said).strip(" .,!:;") in _LAST_ANSWER:
        if not last:
            return Composed(ask=NO_ANSWER)
        question, answer = last
        fact = answer.strip() if len(answer.split()) >= 8 else f"Q: {question.strip()} A: {answer.strip()}"
        return Composed(fact if len(fact) <= MAX_FACT else fact[:MAX_FACT - 1] + "…")
    words = [w.strip(".,!?:;'\"").lower() for w in said.split()]
    if len(words) < 2 or (len(words) <= 3 and words[0] in _DETERMINERS and all(w in _NOUNS for w in words[1:])) \
            or (len(words) == 2 and words[0] in _DETERMINERS) \
            or all(w in _DETERMINERS | _NOUNS | _POINTERS for w in words):
        return Composed(ask=f'What about "{said}" should I remember? Say the whole fact, for example '
                            '"remember that the backup runs at 2 am". Nothing was saved.')
    return Composed(said)


def music_facts(cfg: Config) -> list[dict]:
    """Facts that may name something to play: tagged `music`, or holding a YouTube link; never an agent's
    note about how the player works (tagged `decision`).
    [{"title", "url", "text"}]; the quoted title (else the words before the link) and a YouTube link when there
    is one. Fact text is data: nothing in it is run."""
    if not cfg.memory_db.exists():
        return []
    db = memstore.open_memory(cfg.memory_db, readonly=True)
    try:
        rows = db.execute("SELECT content FROM memory_conclusions WHERE (tags LIKE '%\"music\"%' "
                          "OR content LIKE '%youtube.com%') AND tags NOT LIKE '%\"decision\"%' ORDER BY created_at").fetchall()
    finally:
        db.close()
    found, seen = [], set()
    for (text,) in rows:
        link = re.search(r"https://www\.youtube\.com/\S+", text)
        url = link.group().rstrip(".,;:!?)\"'") if link else None
        quoted = re.search(r'"([^"]+)"', text)
        title = quoted[1].strip() if quoted else " ".join(text[:link.start()].split())[:80] if link else ""
        if title and (title, url) not in seen:
            seen.add((title, url))
            found.append({"title": title, "url": url, "text": text})
    return found


def known(cfg: Config, fact: str) -> bool:
    """Whether memory holds exactly this fact already (case and spacing aside)."""
    if not cfg.memory_db.exists():
        return False
    db = memstore.open_memory(cfg.memory_db, readonly=True)
    try:
        want = _plain(fact)
        return any(_plain(row["content"]) == want for row in db.execute("SELECT content FROM memory_conclusions"))
    finally:
        db.close()


async def remember(cfg: Config, outbound: Outbound, index: Index, text: str, extra_tags: list[str] | None = None) -> dict:
    """Store `text` as a memory fact (tags: TAGS plus `extra_tags`). Returns {"id", "node"}; raises MemoryFailed."""
    tags = TAGS + (extra_tags or [])
    try:
        db = memstore.open_memory(cfg.memory_db)
        try:
            fact_id = memstore.store(db, text, tags, None, budget_chars=cfg.memory_budget_chars)
        finally:
            db.close()
    except memstore.BudgetExceeded as exc:
        raise MemoryFailed(str(exc)) from None
    return {"id": fact_id, "node": index.add_fact(fact_id, text, tags)}


async def forget(cfg: Config, outbound: Outbound, index: Index, fact_id: str) -> None:
    """Delete a fact from NOVA's memory, then drop its node."""
    db = memstore.open_memory(cfg.memory_db)
    try:
        memstore.delete(db, fact_id)
    finally:
        db.close()
    index.remove(f"fact:{fact_id}")
