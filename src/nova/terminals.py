"""NOVA and the terminals: the only code that runs the `herdr` command line (terminals design, phase 1).

herdr answers in JSON on stdout, and with `{"error": {"code", "message"}}` on stderr and exit 1 (a text read is
the text itself). Every call is an argv list, never a shell line, with a minimal environment and a timeout; the
shapes read here are the ones recorded from a real herdr 0.9.5 in tests/fixtures/herdr/. What a terminal shows
is data: it is never sorted, acted on, or sent anywhere but the local model.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from . import player, readout
from .chat import _plain_lower

HERDR_DOWN = "herdr isn't running, so I can't see any terminal."
HERDR_MISSING = "herdr is not installed."
STATES = ("idle", "working", "blocked", "done", "unknown")
TERMINAL_LINES, TERMINAL_CHARS, EXACT_LINES, FALLBACK_LINES, MAX_AGENTS = 60, 6000, 10, 5, 6
STATE_WORDS = {"idle": "is idle", "working": "is working", "blocked": "is waiting for you",
               "done": "is done", "unknown": "is in an unknown state"}
GENERIC = {"shell", "terminal", "pane", "tab", "fish", "bash", "zsh"}  # names that never pick a pane
# a place the sentence names ("in the dotfiles tab", "the nova terminal"): said back when no pane has that name
_NAMES_ONE = re.compile(r"\b(?:in|on|from|my|the)\s+([a-z0-9][\w-]*)\s+(?:tab|pane|terminal)\b"
                        r"|\bw\s+(?:terminalu|zakladce)\s+([a-z0-9][\w-]*)"
                        r"|\b(?:przeczytaj|pokaz)(?:\s+mi)?(?:\s+moj)?\s+terminal\s+([a-z0-9][\w-]*)"
                        r"|\bco\s+pokazuje\s+terminal\s+([a-z0-9][\w-]*)")
_NO_NAME = GENERIC | {"my", "the", "this", "that", "dokladnie", "doslownie", "terminalu"}
MAX_ANSWER = 256 * 1024  # bytes of stdout, and of stderr, read from one herdr call
NAME_CHARS = 60
PROMPT_CHARS = 1000
PROMPT_TIMEOUT_S = 8.0  # herdr waits up to 5 s for the agent to start (`--timeout 5000`)
START_TIMEOUT_S = 35.0  # `agent start` waits up to herdr's default 30 s for the agent to be ready
LABEL_CHARS = 24
NO_ANSWER = "herdr did not answer."
AGENT_WORDS = {"agent", "agents", "claude", "codex", "opencode", "agentowi"}
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b[@-_]")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")  # zero-width and direction marks
EXACT_LINE_CHARS = 400


def _name(raw) -> str:
    """A name or message from herdr, safe to say: no escape sequences or control characters, one line, capped."""
    plain = _CONTROL.sub("", _ANSI.sub("", str(raw or "")))
    return " ".join(plain.split())[:NAME_CHARS].strip()


def recent(text: str, chars: int) -> str:
    """The newest whole lines of terminal output, at most `chars` characters, as they are (code fences,
    underscores and paths kept) without escape sequences and control characters: what the local model reads."""
    text = _INVISIBLE.sub("", re.sub("[\u2028\u2029]", "\n", _ANSI.sub("", text)))
    # as a terminal shows it: what follows a carriage return overwrote the line before it
    lines = (line.rstrip("\r").rsplit("\r", 1)[-1] for line in text.split("\n"))
    plain = "\n".join(_CONTROL.sub("", line).rstrip() for line in lines).strip("\n")
    if len(plain) <= chars:
        return plain
    cut = plain[-chars:]
    return cut if plain[-chars - 1] == "\n" else cut[cut.find("\n") + 1:] if "\n" in cut else cut


class HerdrError(Exception):
    """Why herdr could not answer, as a sentence for the owner. `code`: herdr's error code, or
    "missing" | "timeout" | "unreadable"."""

    def __init__(self, sentence: str, code: str):
        super().__init__(sentence)
        self.code = code


@dataclass(frozen=True)
class Pane:
    id: str
    name: str        # the pane's own label ("" when it has none)
    tab: str         # the tab's label (herdr's default is the tab's number)
    workspace: str   # the workspace's label
    cwd: str
    focused: bool
    process: str = ""  # the foreground process; herdr's pane list does not carry it (`pane process-info` does)
    agent: str = ""    # the kind of agent herdr sees in it ("claude"), "" for none


@dataclass(frozen=True)
class Agent:
    target: str      # what herdr's agent commands take: its unique name, else its pane id
    name: str        # its own name, else its kind ("Claude")
    pane_id: str
    tab: str         # where it is, in words (`place`)
    state: str       # idle | working | blocked | done | unknown


async def _capped(stream) -> bytes:
    """All of a pipe, or HerdrError past MAX_ANSWER bytes (the caller then kills herdr)."""
    data = b""
    while chunk := await stream.read(65536):
        data += chunk
        if len(data) > MAX_ANSWER:
            raise HerdrError("herdr's answer was too long to read.", "unreadable")
    return data


def place(tab: str, workspace: str) -> str:
    """Where a pane is, in words: its tab's label, or its workspace's when the tab has only herdr's number."""
    return workspace if not tab or tab.isdigit() else tab


def find() -> str | None:
    """Where herdr is (tests replace this: they never run the real one)."""
    return player.find_tool("herdr")


class Herdr:
    def __init__(self, command: list[str] | None = None, env: dict | None = None):
        found = find() if command is None else None
        self.command = command if command is not None else ([found] if found else None)
        self.env = env

    def _env(self) -> dict:
        source = os.environ if self.env is None else self.env
        return {**player.child_env(source),
                **{k: source[k] for k in ("HOME", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME") if k in source}}

    async def _run(self, *args: str, timeout: float = 5.0) -> str:
        """herdr's stdout; raises HerdrError for anything else."""
        if not self.command:
            raise HerdrError(HERDR_MISSING, "missing")
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.command, *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, env=self._env(), start_new_session=True)
        except OSError:
            raise HerdrError(HERDR_MISSING, "missing") from None
        try:
            out, err, _ = await asyncio.wait_for(
                asyncio.gather(_capped(proc.stdout), _capped(proc.stderr), proc.wait()), timeout)
        except TimeoutError:
            raise HerdrError(NO_ANSWER, "timeout") from None
        finally:
            if proc.returncode is None:
                player._kill(proc)
                await proc.wait()
        if proc.returncode != 0:
            _raise_error(err)
            _raise_error(out)
            raise HerdrError("I could not read herdr's answer.", "unreadable")
        return out.decode("utf-8", "replace")

    async def call(self, *args: str, timeout: float = 5.0) -> dict:
        """herdr's JSON answer; raises HerdrError."""
        out = (await self._run(*args, timeout=timeout)).encode()
        _raise_error(out)
        try:
            body = json.loads(out)
        except ValueError:
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("result"), dict):
            raise HerdrError("I could not read herdr's answer.", "unreadable")
        return body

    async def _places(self) -> tuple[dict, dict]:
        """({tab id: label}, {workspace id: label})"""
        tabs, spaces = await asyncio.gather(self.call("tab", "list"), self.call("workspace", "list"))
        return ({t["tab_id"]: _name(t.get("label")) for t in _items(tabs, "tabs")},
                {w["workspace_id"]: _name(w.get("label")) for w in _items(spaces, "workspaces")})

    async def panes(self) -> list[Pane]:
        listed, (tabs, spaces) = await asyncio.gather(self.call("pane", "list"), self._places())
        try:
            return [Pane(str(p["pane_id"]), _name(p.get("label")), tabs.get(p.get("tab_id"), ""),
                         spaces.get(p.get("workspace_id"), ""), str(p.get("foreground_cwd") or p.get("cwd") or ""),
                         p.get("focused") is True, agent=str(p.get("agent") or ""))
                    for p in _items(listed, "panes")]
        except (KeyError, TypeError):
            raise HerdrError("I could not read herdr's answer.", "unreadable") from None

    async def agents(self) -> list[Agent]:
        listed, (tabs, spaces) = await asyncio.gather(self.call("agent", "list"), self._places())
        try:
            return [Agent(str(a.get("name") or a["pane_id"]),
                          _name(a.get("name")) or (_name(a.get("agent")) or "an agent").capitalize(), str(a["pane_id"]),
                          place(tabs.get(a.get("tab_id"), ""), spaces.get(a.get("workspace_id"), "")),
                          a.get("agent_status") if a.get("agent_status") in STATES else "unknown")
                    for a in _items(listed, "agents")]
        except (KeyError, TypeError):
            raise HerdrError("I could not read herdr's answer.", "unreadable") from None

    async def prompt(self, target: str, text: str) -> str:
        """Types `text` into the agent and submits it; the state herdr saw after it (working or blocked).
        herdr refuses a blocked agent before typing anything (`agent_blocked`). herdr's own parser takes the
        two arguments after `prompt` as they are, even when the text starts with "-" (checked with 0.9.5).
        No answer in time: code "no_answer" (whether it was sent is not known)."""
        try:
            body = await self.call("agent", "prompt", target, text, "--wait", "--until", "working", "--until", "blocked",
                                   "--timeout", "5000", timeout=PROMPT_TIMEOUT_S)
        except HerdrError as exc:
            if exc.code == "timeout" and str(exc) == NO_ANSWER:
                raise HerdrError(NO_ANSWER, "no_answer") from None
            raise
        agent = body["result"].get("agent")
        state = agent.get("agent_status") if isinstance(agent, dict) else None
        return state if state in STATES else "unknown"

    async def workspace(self) -> str | None:
        """The id of the workspace the owner has in front of them (herdr's focused one), None when none is."""
        listed = await self.call("workspace", "list")
        return next((str(w["workspace_id"]) for w in _items(listed, "workspaces") if w.get("focused") is True), None)

    async def new_tab(self, workspace: str | None, folder: str, label: str) -> str:
        """A new tab whose shell starts in `folder`, without taking the owner's focus; its pane's id."""
        where = ["--workspace", workspace] if workspace else []
        body = await self.call("tab", "create", *where, "--cwd", folder, "--label", label, "--no-focus")
        pane = body["result"].get("root_pane")
        if not isinstance(pane, dict) or not pane.get("pane_id"):
            raise HerdrError("I could not read herdr's answer.", "unreadable")
        return str(pane["pane_id"])

    async def start_claude(self, name: str, pane_id: str) -> None:
        """Starts Claude (no arguments) at the pane's shell prompt; returns once herdr saw it ready for input.
        herdr types only the word `claude` there; the request is given later with `prompt`."""
        await self.call("agent", "start", name, "--kind", "claude", "--pane", pane_id, timeout=START_TIMEOUT_S)

    async def read(self, pane_id: str, lines: int = 60) -> str:
        """The pane's recent output as herdr prints it: raw, uncleaned."""
        return await self._run("pane", "read", pane_id, "--source", "recent", "--lines", str(lines), "--format", "text")


# -- choosing a pane, reading it, listing agents ----------------------------------------------

def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", _plain_lower(text))


def _names(thing: Pane | Agent) -> list[str]:
    """What the owner may call it: its own name, and where it is."""
    where = place(thing.tab, thing.workspace) if isinstance(thing, Pane) else thing.tab
    return [n for n in (thing.name, where) if _words(n) and not set(_words(n)) <= GENERIC]


def _said(name: str, sentence: list[str]) -> bool:
    """Every word of the name is a whole word of the sentence."""
    return all(word in sentence for word in _words(name))


def named(sentence: str, things: list[Pane] | list[Agent]) -> list:
    """Those whose name or tab the sentence names (whole words, any case; generic names never count)."""
    words = _words(sentence)
    return [t for t in things if any(_said(n, words) for n in _names(t))]


def label(pane: Pane) -> str:
    """A pane in words: its own name, else where it is."""
    return pane.name or place(pane.tab, pane.workspace) or "a terminal"


def labels(panes: list[Pane]) -> list[str]:
    """Each pane's label, numbered in herdr's order where several share one ("nova 1", "nova 2")."""
    names, seen, out = [label(p) for p in panes], {}, []
    for name in names:
        seen[name] = seen.get(name, 0) + 1
        out.append(f"{name} {seen[name]}" if names.count(name) > 1 else name)
    return out


def told(found: list[Pane], panes: list[Pane]) -> list[str]:
    """The labels of `found` as NOVA says them among all `panes`."""
    said = dict(zip([p.id for p in panes], labels(panes)))
    return [said[p.id] for p in found]


def which(names: list[str]) -> str:
    return f"Which one: {', '.join(names[:-1])} or {names[-1]}?"


def pick_pane(sentence: str, panes: list[Pane]) -> Pane | str:
    """The pane the sentence names, else the focused one; a sentence (asking which, or saying there is none)
    when that is not exactly one. Never picks one of several silently."""
    found = choose(sentence, panes)
    return which(told(found, panes)) if isinstance(found, list) else found


def choose(sentence: str, panes: list[Pane]) -> Pane | str | list[Pane]:
    """As `pick_pane`, with the panes to ask about as a list instead of the question."""
    if not panes:
        return "No terminal is open in herdr."
    said = f" {' '.join(_words(sentence))} "
    for pane, told in zip(panes, labels(panes)):  # "nova 2", as NOVA asked it
        if told != label(pane) and f" {' '.join(_words(told))} " in said:
            return pane
    found = named(sentence, panes)
    if len(found) > 1:  # "the tests terminal in nova": the one whose own name was said too
        words = _words(sentence)
        found = [p for p in found if p.name and _said(p.name, words)] or found
    if len(found) == 1:
        return found[0]
    if found:
        return found
    asked = _NAMES_ONE.search(_plain_lower(sentence))
    word = asked and next(group for group in asked.groups() if group)
    if word and word not in _NO_NAME:
        return f"No terminal is called {word}."
    focused = [p for p in panes if p.focused]
    if len(focused) == 1:
        return focused[0]
    return panes[0] if len(panes) == 1 else panes


_ORDINAL = (r"first|1st|pierwsz\w*", r"second|2nd|drug\w*", r"third|3rd|trzec\w*", r"fourth|4th|czwart\w*",
            r"fifth|5th|piat\w*", r"sixth|6th|szost\w*")
_NUMBER = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "jeden": "1", "dwa": "2",
           "trzy": "3", "cztery": "4", "piec": "5", "szesc": "6"}
_FILLER = {"the", "one", "that", "this", "please", "ten", "ta", "to", "prosze"}


def chosen(reply: str, names: list[str]) -> int | None:
    """Which of `names` (as NOVA asked "Which one: …?") the whole reply picks: a name ("nova 2", "tests"),
    "the second one" / "drugi", or a bare number (what is left of "hey nova, nova 2" by voice); None for anything
    else. Only the whole reply counts: "nova 2 is broken" picks nothing."""
    said = _words(reply)
    named = [[_NUMBER.get(w, w) for w in _words(n)] for n in names]
    words = [_NUMBER.get(w, w) for w in said if w not in _FILLER]
    for form in ([_NUMBER.get(w, w) for w in said], words):
        if form in named:
            return named.index(form)
    if len(words) != 1:
        return None
    place = next((i for i, form in enumerate(_ORDINAL) if re.fullmatch(form, words[0])), None)
    if place is None and words[0].isdigit():
        ends = [i for i, n in enumerate(named) if n[-1:] == words]
        place = ends[0] if len(ends) == 1 else int(words[0]) - 1
    return place if place is not None and 0 <= place < len(names) else None


def tail(text: str, lines: int) -> str:
    """The last `lines` non-empty lines, each cleaned and capped: plain words that can be spoken."""
    kept = [line for line in (readout.clean(raw, readout.ITEM_CHARS) for raw in text.splitlines()) if line]
    return " ".join(kept[-lines:])


# a shell prompt with nothing typed after it: a lone sign, `user@host:path$`, `[user@host dir]$`, `bash-5.3$`,
# or a ❯ / ➜ prompt. Never output that only ends in one ("Progress: 100%", "Total: 5$").
_PROMPT_ONLY = re.compile(r"[$#>%]|[\w.-]+@[\w.-]+:\S*[$#]|\[[\w.-]+@[\w.-]+(?: [^\]]*)?\][$#]"
                          r"|[\w.-]+-\d+(?:\.\d+)*[$#]|(?:\S+ +)?[❯➜](?: +\S+(?: +git:\(\S+\))?)? *[✗]?")


def exact(text: str, lines: int) -> str:
    """The last `lines` non-empty lines as they are, one per line: only escape sequences, control and invisible
    characters and trailing spaces removed, a line cut at EXACT_LINE_CHARS; a last line that is only a shell
    prompt is skipped (one at most). Capped like `recent`."""
    kept = [line for line in recent(text, len(text)).split("\n") if line.strip()]
    if kept and len(kept[-1].strip()) <= 40 and _PROMPT_ONLY.fullmatch(kept[-1].strip()):
        kept.pop()
    kept = [line if len(line) <= EXACT_LINE_CHARS else line[:EXACT_LINE_CHARS] + "…" for line in kept[-lines:]]
    return recent("\n".join(kept), TERMINAL_CHARS)


def agents_line(agents: list[Agent]) -> str:
    if not agents:
        return "No agent is running in herdr."
    lines = [f"{a.name}{f' in {a.tab}' if a.tab else ''} {STATE_WORDS[a.state]}." for a in agents]
    return f"{readout._count(len(agents), 'agent', 'agents')}. {readout._listed(lines, False, MAX_AGENTS)}"


def said_as(agent: Agent) -> str:
    """"Claude in nova"."""
    return f"{agent.name} in {agent.tab}" if agent.tab else agent.name


_AGENT_FILLER = AGENT_WORDS | {"the", "a", "an", "my", "in", "on", "w", "that", "this", "one"}


def pick_agent(target_words: str, agents: list[Agent]) -> Agent | str:
    """The agent the words name (its name, its kind or where it is), best match first; a sentence when that is
    not exactly one: none running, none called that, or several (asking which). Never picks one of several."""
    if not agents:
        return "No agent is running in herdr."
    words = _words(target_words)
    scores = [sum(_said(n, words) for n in _names(a)) for a in agents]
    found = [a for a, score in zip(agents, scores) if score and score == max(scores)]
    if not found:
        other = [w for w in words if w not in _AGENT_FILLER] or [w for w in words if w in AGENT_WORDS - {"agent", "agents", "agentowi"}]
        if other:
            return f"I see no agent called {' '.join(other)}."
        found = agents  # only "the agent": any of them
    if len(found) == 1:
        return found[0]
    names = [said_as(a) for a in found]
    return f"Which one: {', '.join(names[:-1])} or {names[-1]}?"


def prompt_text(words: str) -> str:
    """The owner's words as a prompt: one line, no escape sequences or control characters, at most PROMPT_CHARS."""
    return " ".join(_CONTROL.sub(" ", _ANSI.sub("", words)).split())[:PROMPT_CHARS].strip()


# -- a new Claude ------------------------------------------------------------------------------

# "claude", "a new claude", "claude code", "claude'owi", "the agent", "agentowi": no tab named, so a new Claude
_BARE_CLAUDE = re.compile(r"(?:(?:the|a|an|my) )?(?:(?:new|nowego|nowy) )?(?:claude(?: ?(?:a|owi))?(?: code)?|agent(?:owi)?)")
_TAIL = {"in", "for", "w", "dla"}           # "… in nova", "… for my-app", "… w projekcie nova"
_BEFORE_NAME = {"the", "my", "project", "projekcie", "repo"}
_AFTER_NAME = {"project", "repo"}


def new_claude(target: str) -> bool:
    """Whether the words naming the agent are only Claude: a new Claude, never one already running."""
    return bool(_BARE_CLAUDE.fullmatch(" ".join(_words(target))))


def _key(name: str) -> str:
    return re.sub(r"[\W_]+", "", _plain_lower(name))


def _projects(root: Path) -> dict[str, Path]:
    """The project folders under `root` by a spoken form of their name: not files, not hidden or `nova-*` folders,
    not worktrees of another repo (their `.git` is a file), not links out of `root`. Two folders said the same
    way are neither."""
    try:
        found = sorted(root.iterdir())
        inside = root.resolve()
    except OSError:
        return {}
    keys: dict[str, list[Path]] = {}
    for p in found:
        if (p.is_dir() and not p.name.startswith(".") and not p.name.lower().startswith("nova-")
                and not (p / ".git").is_file() and p.resolve().is_relative_to(inside)):
            keys.setdefault(_key(p.name), []).append(p)
    return {key: paths[0] for key, paths in keys.items() if len(paths) == 1}


def project(root: Path, prompt: str, place: str = "") -> tuple[Path, str]:
    """(folder, prompt): the project `place` names, or the one the prompt ends with ("… in nova"), which is then
    taken off the prompt; else `root` and the prompt unchanged."""
    folders = _projects(root)
    if place:
        return folders.get(_key(place), root), prompt
    words = prompt.rstrip(" .!?").split()
    if words and _plain_lower(words[-1]) in _AFTER_NAME:
        words = words[:-1]
    for size in (1, 2, 3):
        rest = words[:-size]
        if rest and _plain_lower(rest[-1]) in _BEFORE_NAME:
            rest = rest[:-1]
        if len(rest) > 1 and _plain_lower(rest[-1]) in _TAIL and _key(" ".join(words[-size:])) in folders:
            return folders[_key(" ".join(words[-size:]))], " ".join(rest[:-1])
    return root, prompt


def said_folder(folder: Path) -> str:
    """`~/projects/nova` for a folder in the home."""
    try:
        return str(Path("~") / folder.relative_to(Path.home()))
    except ValueError:
        return str(folder)


def tab_label(prompt: str) -> str:
    """The first 3–4 words of the request, cleaned, at most LABEL_CHARS: the new tab's name."""
    words = re.findall(r"\w[\w'’-]*", _ANSI.sub("", prompt))[:4]
    if len(words) == 4 and len(" ".join(words)) > LABEL_CHARS:
        words.pop()
    return " ".join(words)[:LABEL_CHARS].strip() or "claude"


def agent_name(label: str) -> str:
    """A name herdr has not seen: the label's words and four random hex digits ("fix-the-tests-3f2a")."""
    return f"{'-'.join(_words(label))[:LABEL_CHARS].strip('-') or 'claude'}-{secrets.token_hex(2)}"


def _items(body: dict, key: str) -> list[dict]:
    found = body["result"].get(key)
    if not isinstance(found, list) or not all(isinstance(item, dict) for item in found):
        raise HerdrError("I could not read herdr's answer.", "unreadable")
    return found


def _raise_error(raw: bytes) -> None:
    """Raises herdr's own error when `raw` is one."""
    try:
        error = json.loads(raw).get("error")
    except (ValueError, AttributeError):
        return
    if isinstance(error, dict):
        code = str(error.get("code") or "unreadable")
        raise HerdrError(HERDR_DOWN if code == "server_not_running" else f"herdr said: {_name(error.get('message')) or _name(code)}", code)
