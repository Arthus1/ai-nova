"""NOVA reads out its own state: the Backlog, the runs, one run, the schedules (the `read` command kind).

Every answer is built here, by code, from the real data: short plain sentences that can be spoken. What
the Backlog and a run's output say was written by a note or an agent: it is only read out, never sorted,
acted on or sent anywhere.
"""

from __future__ import annotations

import re
from datetime import datetime

from . import backlog, runs, schedules
from .chat import DEFAULT_SKILL_PROMPT, _plain_lower

SHOWN, ALL = 5, 20      # items read out; "read all …" reads up to ALL
OUTPUT_CHARS = 600      # a run's output is cut at a sentence end about here
ITEM_CHARS = 150
LABEL_CHARS = 80        # a run's prompt as its label
FULL_OUTPUT = "The full output is on the run page."
RUN_ID = re.compile(r"(?<![\w-])r-[0-9a-f]{6}(?![\w-])")
_ALL = re.compile(r"\b(?:all|everything|whole|entire|wszystko|wszystkie|caly|cala|cale)\b")  # without diacritics
STATES = {"queued": "waiting to start", "running": "running", "cancelling": "stopping", "finished": "finished",
          "error": "failed", "cancelled": "cancelled"}


def wants_all(sentence: str) -> bool:
    return bool(_ALL.search(_plain_lower(sentence)))


def clean(text: str, cap: int = OUTPUT_CHARS) -> str:
    """Agent or note text as plain words: code blocks and links named, markdown markers gone, one line,
    at most `cap` characters and a "…": cut at the last sentence end before it, else the last word."""
    return _clean(text, cap)[0]


def _clean(text: str, cap: int) -> tuple[str, bool]:
    """(the clean text, whether anything was cut). Only the first 4 × cap characters are looked at: the
    patterns below never get enough text to stall the core."""
    cut = len(text) > 4 * cap
    text = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]", "", text[:4 * cap])  # terminal colour codes
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", text)
    text = re.sub(r"```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)", "\n(code omitted)\n", text, flags=re.DOTALL)
    text = re.sub(r"!?\[([^\]\n]{0,200})\]\([^)\n]{0,500}\)", r"\1", text)
    text = re.sub(r"<?\b(?:https?://|www\.)[^\s>)]+>?", "(link)", text)
    text = re.sub(r"<[^>]{1,200}>", " ", text)
    lines = []
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:#+\s*|>\s*|[-*+]\s+|\d+[.)]\s+|\|)", "", line)
        line = re.sub(r"[*_`~|]+", " ", line)
        line = " ".join(line.split())
        if line and not re.fullmatch(r"[-=:\s]*", line):
            lines.append(line if line[-1] in ".!?:;,…" else f"{line}.")
    plain = " ".join(lines)
    if len(plain) <= cap:
        return plain, cut
    end = max(plain.rfind(mark, 0, cap) for mark in (". ", "! ", "? "))
    if end >= cap // 3:
        return plain[:end + 1], True
    space = plain.rfind(" ", 0, cap)
    return plain[:space if space > 0 else cap].rstrip(".,;:") + "…", True


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _listed(lines: list[str], every: bool, shown_at_most: int = SHOWN) -> str:
    """At most SHOWN of them (ALL when asked for all), then how many were left out."""
    shown = lines[:ALL if every else shown_at_most]
    more = len(lines) - len(shown)
    return " ".join([*shown, *([f"And {more} more."] if more else [])])


def _sentence(text: str) -> str:
    text = clean(text, ITEM_CHARS)
    return text if not text or text[-1] in ".!?…" else f"{text}."


# -- backlog ------------------------------------------------------------------------------

def read_backlog(cfg, sentence: str) -> tuple[str, str]:
    """(answer, status). Only open items, in file order; one category when the sentence names one."""
    if cfg.vault_dir is None:
        return "I cannot read the backlog: no vault is configured ([vault] dir in nova.toml).", "error"
    try:
        text, _ = backlog.read(cfg.vault_dir / backlog.BACKLOG_FILE)
        conf = backlog.parse_config(backlog.read(cfg.vault_dir / backlog.CONFIG_FILE)[0])
    except (OSError, UnicodeDecodeError) as exc:
        return f"I could not read the backlog: {type(exc).__name__}.", "error"
    if text is None:
        return f"There is no backlog yet: {backlog.BACKLOG_FILE} is not in the vault.", "ok"
    plain = _plain_lower(sentence)
    category = next((c for c in conf.categories
                     if re.search(rf"(?<!\w){re.escape(_plain_lower(c))}(?!\w)", plain)), None)
    items = [i for i in backlog.parse(text, conf) if not i.done and (category is None or i.category == category)]
    where = f" in {category}" if category else ""
    if not items:
        return f"Your backlog has no open items{where}.", "ok"
    lines = [_sentence(i.text) for i in items]
    return f"You have {_count(len(items), 'open item', 'open items')}{where}. {_listed(lines, wants_all(sentence))}", "ok"


# -- runs ---------------------------------------------------------------------------------

def _ago(stamp: str | None, now: datetime) -> str:
    if not stamp:
        return ""
    try:
        seconds = (now - datetime.fromisoformat(stamp)).total_seconds()
    except (ValueError, TypeError):
        return ""
    minutes = int(seconds // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{_count(minutes, 'minute', 'minutes')} ago"
    if minutes < 48 * 60:
        return f"{_count(minutes // 60, 'hour', 'hours')} ago"
    return f"{_count(minutes // 1440, 'day', 'days')} ago"


def _label(run: runs.Run) -> str:
    """The first words of its prompt, or the skill it uses."""
    if run.skill and (not run.prompt.strip() or run.prompt.strip() == DEFAULT_SKILL_PROMPT):
        return f"the {run.skill} skill"
    words = clean(run.prompt, LABEL_CHARS).rstrip(".!?…").split()
    return " ".join(words[:8]) + ("…" if len(words) > 8 else "") or "no prompt"


def _state(run: runs.Run, now: datetime) -> str:
    """"running", "finished 10 minutes ago", "failed 2 hours ago"."""
    words = STATES.get(run.status, run.status)
    ago = _ago(run.finished_at, now) if run.status in runs.FINAL else ""
    return f"{words} {ago}".strip()


def read_runs(db, now: datetime, sentence: str = "") -> str:
    """The runs that are waiting or running, then the ones that ended last: SHOWN in all, each group said
    apart so that an ended run is never counted as going."""
    found = runs.list_runs(db, limit=ALL if wants_all(sentence) else SHOWN)
    if not found:
        return "No runs yet."
    going = db.execute(f"SELECT count(*) FROM runs WHERE status IN ({','.join('?' * len(runs.ACTIVE))})",
                       runs.ACTIVE).fetchone()[0]
    active = "; ".join(f"{_label(r)}, {_state(r, now)}" for r in found if r.status in runs.ACTIVE)
    ended = "; ".join(f"{_label(r)}, {_state(r, now)}" for r in found if r.status not in runs.ACTIVE)
    parts = [f"{_count(going, 'run is', 'runs are')} waiting or running: {active}." if going else "No run is going."]
    if ended:
        parts.append(f"The last finished: {ended}.")
    return " ".join(parts)


def read_run(db, now: datetime, run_id: str | None) -> tuple[str, dict | None]:
    """One run's state and what it said (the latest one without `run_id`); (answer, receipt)."""
    if run_id:
        run = runs.get_run(db, run_id)
        if run is None:
            return f"There is no run {run_id}.", None
        name = f"Run {run.id}, {_label(run)},"
    else:
        row = db.execute("SELECT id FROM runs ORDER BY queued_at DESC, rowid DESC LIMIT 1").fetchone()
        if row is None:
            return "No runs yet.", None
        run = runs.get_run(db, row["id"])
        name = f"Your last run, {_label(run)},"
    if run.status in runs.FINAL:
        state = f"{name} {_state(run, now)}."
    else:
        started = _ago(run.started_at, now)
        state = f"{name} is {STATES.get(run.status, run.status)}{f'; it started {started}' if started else ''}."
    if run.status == "error" and run.error:
        state += f" The error: {_sentence(run.error)}"
    output, cut = _clean(run.output or "", OUTPUT_CHARS)
    if not output:
        said = " It has said nothing yet." if run.status not in runs.FINAL else " It said nothing."
    else:
        said = f" {'It said' if run.status in runs.FINAL else 'So far it said'}: {output}"
        if cut:
            said += f" {FULL_OUTPUT}"
    return state + said, {"kind": "read", "subject": "run", "id": run.id}


# -- schedules ----------------------------------------------------------------------------

def _when(stamp: str, now: datetime) -> str:
    at = datetime.fromisoformat(stamp).astimezone(now.tzinfo)
    days = (at.date() - now.date()).days
    day = "today" if days == 0 else "tomorrow" if days == 1 else f"{at:%A} {at.day} {at:%B}"
    return f"{day} at {at:%H:%M}"


def read_schedules(db, cfg, now: datetime, sentence: str = "") -> str:
    """The enabled schedules that will fire, soonest first."""
    upcoming = sorted((s for s in schedules.list_schedules(db) if s.enabled and s.next_run_at),
                      key=lambda s: datetime.fromisoformat(s.next_run_at))
    if not upcoming:
        return "Nothing is scheduled."
    lines = [f"{_sentence(s.label).rstrip('.')}, {_when(s.next_run_at, now)}." for s in upcoming]
    answer = f"{_count(len(upcoming), 'schedule is', 'schedules are')} coming up. {_listed(lines, wants_all(sentence))}"
    return answer
