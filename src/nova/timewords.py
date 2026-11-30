"""Time words as spoken ("tomorrow at 15:00", "co poniedziałek o 8") into a cron line or one date and time.

Code, not a model: English and Polish, local time. Anything it does not fully recognise is None,
so the caller asks "When?" instead of guessing.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta

_DAYS = (  # cron name, English name, pattern on lower-case text without diacritics
    ("mon", "Monday", r"mondays?|mon|poniedzial\w*"),
    ("tue", "Tuesday", r"tuesdays?|tues?|wtor\w*"),
    ("wed", "Wednesday", r"wednesdays?|wed|srod\w*"),
    ("thu", "Thursday", r"thursdays?|thurs?|thu|czwart\w*"),
    ("fri", "Friday", r"fridays?|fri|piat(?:ek|ki|ku)"),
    ("sat", "Saturday", r"saturdays?|sat|sobot\w*"),
    ("sun", "Sunday", r"sundays?|sun|niedziel\w*"),
)
_WEEKDAY = re.compile(r"\b(?:" + "|".join(f"(?P<{cron}>{pattern})" for cron, _, pattern in _DAYS) + r")\b")
_NUMBER = r"(?P<n>\d{1,3}|an?|one|pol|half an?)"
_UNIT = r"(?P<unit>minut\w*|min|hours?|godzin\w*|h)"
_RELATIVE = re.compile(rf"^(?:in|za)\s+(?:{_NUMBER}\s+)?{_UNIT}$")
_FROM_NOW = re.compile(rf"^{_NUMBER}\s+{_UNIT}\s+from now$")  # "50 minutes from now"
_DAILY = re.compile(r"\b(?:every ?day|each day|daily|codziennie|co ?dzien|kazdego dnia)\b")
_WEEKDAYS = re.compile(r"\b(?:every weekday|(?:on )?weekdays|w dni (?:robocze|powszednie))\b")
_EVERY = re.compile(r"\b(?:every|each|co|w kazd\w+|kazd\w+)\b")
_OFFSETS = ((re.compile(r"\b(?:the day after tomorrow|pojutrze)\b"), 2), (re.compile(r"\b(?:tomorrow|jutro)\b"), 1),
            (re.compile(r"\b(?:today|dzisiaj|dzis)\b"), 0))
_NOON = re.compile(r"\b(?:(?:at )?noon|w poludnie)\b")
_MIDNIGHT = re.compile(r"\b(?:(?:at )?midnight|o polnocy)\b")
_CLOCK = re.compile(r"(?<![\w:.])(?P<at>(?:at|o godzinie|o|godzina)\s+)?(?P<h>\d{1,2})(?:[:.](?P<m>\d{2}))?"
                    r"\s*(?P<half>am|pm|a\.m\.?|p\.m\.?)?(?![\w:])")  # the last dot of "10 a.m." is trimmed with the sentence's
_LATE = re.compile(r"\b(?:in the (?:evening|afternoon)|wieczorem|po poludniu)\b")
_EARLY = re.compile(r"\b(?:in the morning|rano)\b")
# Polish weekdays in the plural repeat ("w poniedziałki"). Read with their diacritics, where they
# are written: "w niedzielę" is one Sunday, "w niedziele" every Sunday.
_PLURAL_PL = re.compile(r"\b(?:poniedzia[łl]ki|wtorki|[śs]rody|czwartki|pi[ąa]tki|soboty|niedziele)\b")
_FILLER = re.compile(r"\b(?:at|on|o|w|we|na|the|this|next|and|i|oraz|godzinie)\b|[\s.]")


@dataclass(frozen=True)
class When:
    cron: str | None        # five fields, local time
    at: datetime | None     # or one date and time
    said: str               # how NOVA reads it back: "every Monday at 08:00"


def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.lower().replace("ł", "l"))
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _take(pattern: re.Pattern, text: str) -> tuple[re.Match | None, str]:
    match = pattern.search(text)
    return (match, text[:match.start()] + " " + text[match.end():]) if match else (None, text)


def _clock(text: str) -> tuple[tuple[int, int] | None, str]:
    """(hour, minute) from "at 8", "15:00", "8 pm", "o 20", "noon", and the text without it."""
    for pattern, hour in ((_NOON, 12), (_MIDNIGHT, 0)):
        match, rest = _take(pattern, text)
        if match:
            return (hour, 0), rest
    for match in _CLOCK.finditer(text):
        if not (match["at"] or match["m"] or match["half"]):
            continue  # a bare number is not a time
        hour, minute, half = int(match["h"]), int(match["m"] or 0), (match["half"] or "").replace(".", "")
        rest = text[:match.start()] + " " + text[match.end():]
        late, rest = _take(_LATE, rest)
        _, rest = _take(_EARLY, rest)
        if half and not 1 <= hour <= 12:
            return None, text
        if half:
            hour = hour % 12 + (12 if half == "pm" else 0)
        elif late and hour < 12:
            hour += 12
        return ((hour, minute), rest) if hour <= 23 and minute <= 59 else (None, text)
    return None, text


def _local(wall: datetime) -> datetime:
    """A wall-clock time with this machine's offset on that day (summer and winter time differ)."""
    return wall.replace(tzinfo=None).astimezone()


def parse(words: str, now: datetime) -> When | None:
    """`now` is local time. None when the words are not, in full, a time NOVA knows."""
    text = re.sub(r"[,;!?]", " ", _plain(words)).strip(" .")
    spaced = " ".join(text.split())
    relative = _RELATIVE.match(spaced) or _FROM_NOW.match(spaced)
    if relative:
        n = relative["n"]
        amount = 1.0 if n in (None, "a", "an", "one") else 0.5 if n in ("pol", "half a", "half an") else float(n)
        minutes = amount * (1 if relative["unit"].startswith("min") else 60)
        if not minutes:
            return None
        at = (now.replace(second=0, microsecond=0) + timedelta(minutes=minutes)).astimezone()
        return When(None, at, _said(at))
    clock, text = _clock(text)
    if clock is None:
        return None  # a day without an hour is not a time
    hour, minute = clock
    daily, text = _take(_DAILY, text)
    weekdays, text = _take(_WEEKDAYS, text)
    every, text = _take(_EVERY, text)
    named = [m.lastgroup for m in _WEEKDAY.finditer(text)]
    plural = any(m.group().endswith("days") for m in _WEEKDAY.finditer(text)) or _PLURAL_PL.search(words.lower())
    text = _WEEKDAY.sub(" ", text)
    offset = None
    for pattern, days in _OFFSETS:
        match, text = _take(pattern, text)
        if match and offset is None:
            offset = days
    if _FILLER.sub("", text):
        return None  # words nobody asked this code to understand: never guess
    stamp = f"{hour:02d}:{minute:02d}"
    repeats = bool(daily or weekdays or every or plural)
    if repeats:
        if offset is not None or sum(map(bool, (daily, weekdays, named))) != 1:
            return None
        days = "*" if daily else "mon-fri" if weekdays else ",".join(dict.fromkeys(named))
        names = "day" if daily else "weekday" if weekdays else " and ".join(
            english for cron, english, _ in _DAYS if cron in named)
        return When(f"{minute} {hour} * * {days}", None, f"every {names} at {stamp}")
    if len(named) > 1 or (named and offset is not None):
        return None
    # the date and the hour as the clock on the wall shows them, then that day's offset
    wall = now.replace(tzinfo=None, hour=hour, minute=minute, second=0, microsecond=0)
    if named:
        wall += timedelta(days=([cron for cron, _, _ in _DAYS].index(named[0]) - now.weekday()) % 7)
        if _local(wall) <= now:
            wall += timedelta(days=7)
    elif offset is not None:
        wall += timedelta(days=offset)
    elif _local(wall) <= now:
        wall += timedelta(days=1)  # a bare hour means the next time the clock shows it
    at = _local(wall)
    return When(None, at, _said(at)) if at > now else None


def _said(at: datetime) -> str:
    return f"on {at:%A} {at.day} {at:%B %Y} at {at:%H:%M}"
