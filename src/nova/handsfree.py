"""Hands-free: "hey NOVA" on this machine's microphone, spoken replies on its speakers, no browser.

While it is on, a listening process (listenworker.py) records the microphone and hands over one utterance
at a time; the voice worker's one Whisper model turns it into text here. Text that does not start with the
wake phrase (while music plays: has none in it) is compared and dropped: it is never logged, sent or stored, and the audio of an utterance
exists only in memory (a 0700 folder under $XDG_RUNTIME_DIR while Whisper reads it). A sentence for NOVA goes
through the same turn as a typed one (chat.run_turn), in one "Voice <date>" conversation per day, and the
answer is spoken with the voice worker and `pw-play`.
"""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import functools
import io
import json
import math
import os
import re
import shutil
import struct
import sys
import time
import unicodedata
import uuid
import wave
from array import array
from collections import deque
from datetime import date, datetime
from pathlib import Path

from . import chat, commands, system
from .config import Config
from .net import own_log
from .player import child_env
from .voice import Voice, VoiceError, _kill

# --raw: without it pw-record wraps what it writes to stdout in a Sun .au file (big-endian samples)
RECORD = ["pw-record", "--raw", "--rate", "16000", "--channels", "1", "--format", "s16", "-"]
PLAY = ["pw-play"]
READY_TIMEOUT_S = 60
ASK_S = 8       # after the bare wake phrase's chime: how long the sentence may take to start
REPLY_S = 10    # after "Go ahead?": how long a yes or no may take to start
ECHO_TAIL_S = 0.3  # speech that starts this soon after NOVA stopped speaking is still its own voice
# After the short chime that answers the bare wake phrase: speech whose start came in more than this before the
# chime ended is the microphone hearing the chime (0.17 s long, so up to ~120 ms of detector and microphone
# latency); speech that came in later is the owner's, and its audio before that moment (the chime, in the
# listener's 0.256 s pre-roll) is cut off before Whisper hears it.
CHIME_EARLY_S = 0.05
MUSIC_POLL_S = 2   # how often the level that counts as speech follows the player
DUCK, DUCK_MIN = 0.2, 5  # the player's volume when it cannot be paused: a fifth, at least 5
KEEP = 3           # utterances that may wait to be transcribed; older ones are dropped unheard
BACKOFF_S = (2, 5, 15, 30)  # waits before listening is started again after it ended on its own
SILENT_ERROR = "The microphone delivers silence: every sample is the same, so nothing can be heard."
SILENT_WSL = (" On WSL this is WSLg's microphone after a recording was closed: run `wsl --shutdown` in Windows and "
              "start the distro again. The wslg-mic-hold service in the README's Windows (WSL) section keeps it "
              "from happening.")
SETTLED_S = 60     # listening that lasted this long starts the waits from the first again
SAME = 0.8         # how alike an utterance and NOVA's own sentence must be to count as its echo
FINISH_MAX_S, FINISH_MAX_CHARS = 60, 600  # a sentence stops growing there and is acted on as it is
PAD = bytes(2 * 16000 * 300 // 1000)  # 300 ms of silence at both ends: Whisper is poor on clips under a second
CHECK_SENTENCE = "Hey NOVA, what time is it?"
MIN_CHUNK = 25

# What Whisper `small` writes for "hey NOVA", "OK NOVA" and "NOVA" (measured on NOVA's own voices fed in
# place of the microphone, 2026-11-25): "Nova" nearly always, now and then "Novo"; "Novo" counts only when
# a comma or a full stop follows or the utterance ends there. NOVA hears English only (since 2026-11-27): the
# Polish forms ("hej", "okej", "nowa") were what Whisper wrote when it guessed Polish, and are gone with that
# guess. Two names that start with Nova are left out. Rarer mishearings ("no vo", "no more") are left out on
# purpose: a false wake is worse than a missed one. "Nova's plan" and "Nova-poshta" are not the wake phrase either; a spaced dash is a pause ("Nova - turn on").
# Whisper often writes NOVA as "Noah" for accented speech. It is a name, so it
# counts only behind hey / OK ("Hey Noah, …"), never alone.
_NOAH = r"|(?(hey)noah\b(?!['’–—-])|(?!))"
_WAKE = re.compile(r"^\W*(?:(?P<hey>hey|ok|okay)\W+)?"
                   r"(?:nova\b(?!['’–—-]|\s+(?:scotia|poshta)\b)|novo(?=\s*(?:[,.!?]|$))" + _NOAH + r")\W*",
                   re.IGNORECASE)
# While music plays the listener cuts it into short pieces, and the owner's words come glued behind lyrics:
# the wake phrase may be anywhere in a piece. "hey NOVA" (or "ok NOVA") anywhere wakes; a bare "NOVA" only
# when the words after it are one of the player's controls ("NOVA, next"): lyrics about a nova must not.
_WAKE_IN = re.compile(r"(?<!\w)(?:(?P<hey>hey|ok|okay)\W+)?"
                      r"(?:nova\b(?!['’–—-]|\s+(?:scotia|poshta)\b)|novo(?=\s*(?:[,.!?]|$))" + _NOAH + r")",
                      re.IGNORECASE)
STOP = ("stop", "wait", "nova stop")
# after "Go ahead?" only these whole utterances are a reply by voice; "ok", "sure", "go" are too easy to overhear
CLEAR_YES, CLEAR_NO = ("yes", "confirm"), ("no", "cancel")  # English only: typed chat keeps commands.CLEAR_YES
ALSO = {"yeah": "yes", "yep": "yes", "nope": "no"}  # what Whisper also writes for a spoken yes or no
# Whisper writes fluent sentences for noise too. An utterance is not speech for NOVA when Whisper doubts by
# its own figures that anybody spoke. Every utterance is transcribed as English (the worker forces it).
NO_SPEECH, LOGPROB = 0.6, -1.0
DIAG_KEEP, DIAG_S = 100, 30 * 60  # diagnostics: the records kept, and when they switch themselves off
DIAG_TEXT, DIAG_TEXT_S = 300, 10 * 60  # diagnostics with text: characters of a transcript; they end sooner
CLIP = 30934  # a 16-bit sample at or above -0.5 dBFS is clipped
NEAR = ("heynova", "oknova", "okaynova", "nova")  # a near miss is this far off (<= 2)


class HandsFreeError(Exception):
    """Why listening stopped, in words for the owner. `retry`: starting again may help."""

    def __init__(self, message: str, retry: bool = True):
        super().__init__(message)
        self.retry = retry


def wake(text: str) -> str | None:
    """The sentence after the wake phrase ("" for the phrase alone); None when the text is not for NOVA.
    A wake phrase said twice ("Hey NOVA, hey NOVA, what time is it") is stripped twice."""
    found = _WAKE.match(text)
    if not found:
        return None
    rest = text[found.end():].strip()
    return wake(rest) if _WAKE.match(rest) else rest


def wake_in(text: str, command) -> str | None:
    """While music plays: the sentence after a wake phrase anywhere in the text, everything before it
    dropped; None when there is none. A bare "NOVA" counts only before a player control: `command(sentence)`
    (commands.fixed) sorts it as a play that is not a play with words."""
    for found in _WAKE_IN.finditer(text):
        rest = wake(text[found.start():])
        if rest is None:
            continue
        if found["hey"]:
            return rest
        said = command(rest) if rest else None
        if said is not None and said.kind == "play" and said.fields.get("action") != "play":
            return rest
    return None


def unwake(text: str) -> str:
    """Without a wake phrase said again where none was needed; the text itself when nothing else is left."""
    return wake(text) or text


def _words(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", chat._plain_lower(text)).split())


def is_stop(text: str) -> bool:
    """The whole utterance, with or without the wake phrase, is one of the words that end NOVA's speech."""
    return _words(text) in STOP or _words(unwake(text)) in STOP


def clear_reply(text: str) -> str | None:
    """The reply to "Go ahead?" when the whole utterance is a clear yes or no; None for anything else."""
    said = _words(unwake(text))
    said = ALSO.get(said, said)
    return said if said in CLEAR_YES or said in CLEAR_NO else None


def noise(answer: dict) -> bool:
    """The voice worker's answer for an utterance reads like noise, not like the owner speaking. Without
    Whisper's figures (it wrote no words) nothing says that it was speech."""
    doubt, sure = answer.get("no_speech_prob"), answer.get("avg_logprob")
    return doubt is None or sure is None or doubt > NO_SPEECH or sure < LOGPROB


def wake_form(text: str) -> tuple[str, str]:
    """Which wake form the text has (hey-nova, ok-nova, nova, novo, noah or none) and where: start (it wakes
    NOVA), inside (it would only over music) or none."""
    found, where = _WAKE.match(text), "start"
    if not found:
        found, where = _WAKE_IN.search(text), "inside"
    if not found:
        return "none", "none"
    name = re.search(r"no(?:ah|vo|va)", found[0], re.IGNORECASE)[0].lower()
    if name != "nova":
        return name, where
    hey = (found["hey"] or "").lower()
    return ("hey-nova" if hey == "hey" else "ok-nova" if hey else "nova"), where


def _distance(a: str, b: str) -> int:
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        row, last = [i], row
        for j, y in enumerate(b, 1):
            row.append(min(last[j] + 1, row[j - 1] + 1, last[j - 1] + (x != y)))
    return row[-1]


def near_wake(text: str) -> bool:
    """The text does not wake NOVA, but its first words, run together, are at most two letters away from a
    wake phrase ("hey noba", "okay know a", "Noah, …"). Up to three words, because Whisper
    splits a name ("know a"); never shorter than the phrase, so "no" is not a near "nova"."""
    if wake(text) is not None:
        return False
    words = _words(text).split()[:3]
    tries = ["".join(words[:n]) for n in range(1, len(words) + 1)]
    return any(len(t) >= len(n) and _distance(t, n) <= 2 for t in tries for n in NEAR)


def levels(pcm: bytes) -> tuple[float | None, float | None]:
    """(mean, peak) level of 16-bit PCM in dBFS, to a tenth; (None, None) without samples."""
    samples = array("h", pcm[:len(pcm) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    if not samples:
        return None, None
    mean = sum(x * x for x in samples) / len(samples) / 32768 ** 2
    peak = max(abs(x) for x in samples) / 32768
    return round(10 * math.log10(max(mean, 1e-12)), 1), round(20 * math.log10(max(peak, 1e-6)), 1)


def clipped(pcm: bytes) -> float | None:
    """The share of 16-bit PCM samples at or above -0.5 dBFS, to a thousandth; None without samples."""
    samples = array("h", pcm[:len(pcm) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    return round(sum(abs(x) >= CLIP for x in samples) / len(samples), 3) if samples else None


def shown(text: str) -> tuple[str, bool]:
    """A transcript for diagnostics with text: control characters out, at most DIAG_TEXT characters; and
    whether it was cut there."""
    kept = "".join(c for c in text if unicodedata.category(c)[0] != "C")
    return kept[:DIAG_TEXT], len(kept) > DIAG_TEXT


class Diag:
    """Counts-only diagnostics: what Hands-free did with each utterance, so a missed "hey NOVA" can be traced.
    Off until switched on (POST /api/voice/handsfree/diag); off clears it; it switches itself off after DIAG_S.
    The last DIAG_KEEP records live in memory only: never written to disk, logged or kept across a restart.
    A record holds counts and labels only (at, mode, phase, speech_ms, level_db, clipped, outcome, Whisper's
    language / no_speech_prob / avg_logprob, words, wake, wake_at, near_wake, and for ignored:below-bar
    the detector's highest chance `vad_max` and the `bar` it needed): no audio, ever, and no text, unless the
    owner switched it on with text (`text`, only with the same switch that turns diagnostics on; it ends with
    them, after DIAG_TEXT_S at most; Hands-free says aloud when it starts and ends). Then each record of a
    transcribed utterance also has `text` and `text_cut` (`shown`): in this memory only, never
    logged, written or sent anywhere else, gone when diagnostics stop, switch themselves off or NOVA restarts.
    `clipped` is the share of samples at or above -0.5 dBFS (None without audio).
    `speech_ms` is the whole utterance in every record (lead-in, speech and the silence that ended it): the
    length of its PCM, or for dropped:short the same length as the listener measured it. `language` is en
    (Whisper is told English) or None. `mode` and `phase` are NOVA's when the record was made; for dropped:queue that is when the utterance
    was pushed out, not when it was heard.

    `outcome`, and where it is decided:
      dropped:short      the listener's minimum length (listenworker's `dropped` event; `_Events.put`)
      dropped:queue      more than KEEP utterances waited; the oldest went unheard (`_Events.put`)
      dropped:echo       began while NOVA played a sound or in the tail after it (`_hear`, `_stop_heard`), or
                         while NOVA speaks, reads like the sentence it is playing (`_stop_heard`)
      dropped:stale      began before NOVA's last step ended (a turn, or the music before the pause) (`_hear`)
      dropped:not-stop   heard while NOVA speaks and not a stop word: only "stop" counts then (`_stop_heard`)
      transcribe-failed  the voice worker could not transcribe this one utterance (`_transcribe`)
      dropped:noise      Whisper's figures say no speech (`noise`: no_speech_prob, avg_logprob) (`_hear`)
      dropped:empty      Whisper wrote nothing (`_loop`, `_finish`, `_reply`)
      dropped:no-wake    no wake phrase at the start (over music: none anywhere) (`_loop`, `_piece`)
      woke:bare          the wake phrase alone: NOVA chimes (`_loop`)
      continued          joined to the sentence by the finish window (`_finish`)
      sentence           the utterance that began the sentence that went to the turn (`_loop`)
      stop               a stop word that cut NOVA's speech (`_stop_heard`)
      reply:yes, reply:no, reply:unclear   the answer to "Go ahead?" (`_converse`)
      ignored:below-bar  a loud stretch that started no utterance: the detector's chance or the level stayed
                         below the mode's bar (listenworker.Ignored; `_ignored`)"""

    def __init__(self):
        self.records: deque = deque(maxlen=DIAG_KEEP)
        self.total = 0  # records added since it was switched on (`nova voice-diag` follows it)
        self.since: str | None = None
        self.text = False  # with text: see above
        self._on_at: float | None = None

    def on(self) -> bool:
        if self._on_at is not None and time.monotonic() - self._on_at >= (DIAG_TEXT_S if self.text else DIAG_S):
            self.switch(False)
        return self._on_at is not None

    def switch(self, enabled: bool, text: bool = False) -> None:
        """`text` counts only when this switches diagnostics on: it is never added to a session later."""
        if enabled and self._on_at is None:
            self._on_at, self.since = time.monotonic(), datetime.now().isoformat(timespec="seconds")
            self.text = text
        elif not enabled:
            self._on_at = self.since = None
            self.text = False
            self.records.clear()
            self.total = 0

    def add(self, record: dict) -> None:
        if self.on():
            if not self.text:  # a record made in an earlier session with text keeps none of it
                record = {k: v for k, v in record.items() if k not in ("text", "text_cut")}
            self.records.append(record)
            self.total += 1

    def status(self) -> dict:
        return {"enabled": self.on(), "since": self.since, "total": self.total, "text": self.text,
                "records": list(self.records)}


def is_no(text: str) -> bool:
    return clear_reply(text) in CLEAR_NO


def in_ram(path: Path, mounts: str | None = None) -> bool:
    """Whether `path` lies on a file system that lives in memory (tmpfs or ramfs), by /proc/mounts."""
    if mounts is None:
        try:
            mounts = Path("/proc/mounts").read_text()
        except OSError:
            return False
    kind, best = "", -1
    for line in mounts.splitlines():
        parts = line.split()
        if len(parts) >= 3 and path.resolve().is_relative_to(parts[1]) and len(parts[1]) > best:
            kind, best = parts[2], len(parts[1])
    return kind in ("tmpfs", "ramfs")


class _Events:
    """What the listening process sent and nobody has taken yet. At most KEEP utterances wait: when
    NOVA is busy, the oldest are dropped unheard. `note(outcome, event, ms)` hears of noises and drops."""

    def __init__(self, note=None, ignored=None, silent=None):
        self._items: deque = deque()
        self._some = asyncio.Event()
        self._note = note
        self.ignored = ignored or (lambda event: None)  # the listener's ignored:below-bar, for diagnostics
        self.silent = silent or (lambda flat: None)  # the listener's silent / live: the microphone went flat or came back

    def put(self, event: tuple, ms: int | None = None) -> None:
        if event[0] == "dropped" and self._note:
            self._note("dropped:short", event, ms)
        if event[0] == "utterance":  # the starts and noises before it say nothing any more
            self._items = deque(e for e in self._items if e[0] in ("utterance", "end"))
        self._items.append(event)
        waiting = [e for e in self._items if e[0] == "utterance"]
        if len(waiting) > KEEP:
            self._items.remove(waiting[0])
            if self._note:
                self._note("dropped:queue", waiting[0])
        self._some.set()

    def empty(self) -> bool:
        return not self._items

    def get_nowait(self) -> tuple:
        if not self._items:
            raise asyncio.QueueEmpty
        return self._items.popleft()

    async def get(self) -> tuple:
        while not self._items:
            self._some.clear()
            await self._some.wait()
        return self._items.popleft()


def speakable(text: str, said: int, done: bool = False) -> list[str]:
    """The chunks of a growing answer that can be spoken now, when `said` of them already were. The last
    chunk waits until the answer is `done`: it may still grow, or take a short tail. So a streamed answer
    is spoken in exactly the chunks of `sentences()`, and a list marker never arrives without its line."""
    chunks = sentences(text)
    return chunks[said:] if done else chunks[said:-1]


def _plain(line: str) -> str:
    line = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line)
    line = re.sub(r"^\s*(?:#+\s+|[-*]\s+|\d+\.\s+)", "", line)
    line = re.sub(r"[*_`]", "", line)
    # emoji and what joins them (symbols, modifiers, joiners, variation selectors) read badly aloud
    kept = "".join(c for c in line if unicodedata.category(c) not in ("So", "Sk", "Cs", "Cf") and c != "\ufe0f")
    return " ".join(kept.split())


def sentences(text: str) -> list[str]:
    """An answer cut into speakable chunks, by the rule of the UI's `sentences` (ui/src/lib/voice.ts):
    markdown removed, split at sentence ends, short pieces joined to the next. Emoji are dropped too."""
    pieces = [p.strip() for line in text.split("\n") for p in re.split(r"(?<=[.!?…])\s+", _plain(line))]
    chunks: list[str] = []
    carry = ""
    for piece in filter(None, pieces):
        joined = f"{carry} {piece}" if carry else piece
        if len(joined) < MIN_CHUNK:
            carry = joined
        else:
            chunks.append(joined)
            carry = ""
    if carry:
        if chunks:
            chunks[-1] += f" {carry}"
        else:
            chunks.append(carry)
    return chunks


def _wav(pcm: bytes, rate: int = 16000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


def _chime(notes: tuple = (660.0, 880.0)) -> bytes:
    """Short notes, a sixth of a second each; two rising ones by default."""
    rate = 22050
    n = rate // 6
    return _wav(b"".join(
        struct.pack("<h", int(9000 * math.sin(2 * math.pi * hz * i / rate) * min(1.0, i / 200, (n - i) / 1500)))
        for hz in notes for i in range(n)), rate)


CHIME = _chime()
REPLY_TONE = _chime((1320.0,))  # one high note: the reply window after "Go ahead?" is open now


def _file(cfg: Config) -> Path:
    return cfg.voice_dir / "voice.json"


def _saved(path: Path) -> bool | None:
    try:
        return json.loads(path.read_text())["enabled"] is True
    except (OSError, ValueError, KeyError, TypeError):
        return None


def wanted(cfg: Config) -> bool:
    """Whether Voice is switched on: one switch for the voice worker and listening. The saved choice; until it
    is saved, the old Hands-free switch's saved choice (handsfree.json; an explicit off wins over the config, so
    the microphone is never switched on for someone who switched it off), else [voice] enabled or hands_free."""
    for path in (_file(cfg), cfg.voice_dir / "handsfree.json"):
        saved = _saved(path)
        if saved is not None:
            return saved
    return cfg.voice_hands_free or cfg.voice_enabled


def save(cfg: Config, enabled: bool) -> None:
    cfg.voice_dir.mkdir(parents=True, exist_ok=True)
    tmp = _file(cfg).with_suffix(".tmp")
    tmp.write_text(json.dumps({"enabled": enabled}))
    tmp.replace(_file(cfg))


async def _spawn(*command: str, **how) -> asyncio.subprocess.Process:
    """Starts a child of its own session. Switching off while it is being started still ends it: a
    recorder or a sound must never be left running with nobody holding it."""
    starting = asyncio.ensure_future(asyncio.create_subprocess_exec(*command, start_new_session=True, **how))
    try:
        return await asyncio.shield(starting)
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            proc = await starting
            _kill(proc)
            await proc.wait()
        raise


def _quietly(hook):
    """A diagnostics hook on the listening path: a bug in it switches diagnostics off, never stops listening."""
    @functools.wraps(hook)
    def run(self, *args, **kwargs):
        try:
            return hook(self, *args, **kwargs)
        except Exception:  # noqa: BLE001
            self._rec = self._held = None
            with contextlib.suppress(Exception):
                self.diag.switch(False)
            return None
    return run


class HandsFree:
    def __init__(self, cfg: Config, voice: Voice, listener: list[str] | None = None,
                 record: list[str] | None = None, play: list[str] | None = None, env=None):
        self.cfg = cfg
        self.voice = voice
        self.deps: chat.Deps | None = None  # set by create_app: the turn a sentence goes through
        self._listener = listener or [sys.executable, "-m", "nova.listenworker"]  # tests pass fakes
        self._record = record or RECORD
        self._play_command = play or PLAY
        self._env = child_env(os.environ if env is None else env)
        self.state = "off"   # off | starting | listening | error
        self.detail = ""
        self.phase = ""      # while listening: listening | heard | thinking | speaking
        self.heard = ""      # the sentence for NOVA being handled; never anything without the wake phrase
        self.error = ""      # why the last reply could not be spoken
        self.silent = False  # the microphone delivers digital silence (every sample the same)
        self._task: asyncio.Task | None = None
        self._ready = asyncio.Event()
        self._proc: asyncio.subprocess.Process | None = None
        self._events = _Events()
        self._ram: Path | None = None    # where an utterance's audio is while Whisper reads it: in memory
        self._as = "normal"  # what the listening process was last told counts as speech
        self._deaf_until = 0.0           # speech that began before this is NOVA's own voice, or stale
        self._tone_end = -math.inf       # when the last bare-wake chime ended (`CHIME_EARLY_S`)
        self._kept: tuple | None = None  # an event that came after the window it was read in
        self._more_until = 0.0           # speech that starts by then continues the sentence (the finish window)
        self._saying = ("", math.inf)    # the sentence being played, as words, and when it started
        self._paused = False             # NOVA paused the player and will resume it
        self._turning = False            # from the wake phrase until the turn is over
        self._lowered: int | None = None  # the player's volume before NOVA lowered it (it could not be paused)
        self._stage = "sorting"          # of the turn: sorting | answering | acting (a stop word no longer cancels it)
        self._connections: list[dict] = []  # what the last spoken turn connected to
        self.diag = Diag()
        self._window = "listening"  # for diagnostics: listening | finish-window | yes-window | reply-window | speaking
        self._sound_from = 0.0      # when NOVA's last sound began (inf: the deaf window is the music's)
        self._rec: dict | None = None   # the diagnostics record of the utterance being handled
        self._held: dict | None = None  # that of the utterance that began the sentence, until the turn
        self._diag_told = False  # whether the listening process was last told diagnostics are on
        self._text_said = False  # whether NOVA last said aloud that diagnostics with text are on

    # -- on and off -------------------------------------------------------------------------

    async def start(self) -> None:
        """Returns once it is listening, or in error. Switches Voice on: the one Whisper model lives there."""
        if self._task is None or self._task.done():
            self._ready = asyncio.Event()
            self._task = asyncio.create_task(self._run())
        await self._ready.wait()

    async def stop(self) -> None:
        """Ends the listening process at once: nothing records after this returns."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.state, self.detail, self.error, self.silent = "off", "", "", False
        self._ready.set()  # a start() still waiting (another client's "on") returns: it is off now

    def status(self) -> dict:
        """`enabled`: switched on, also while it waits to try again after an error. `connections`: what the
        last spoken turn connected to (they are kept out of the log `nova drill` reads)."""
        return {"enabled": self._task is not None and not self._task.done(), "state": self.state,
                "detail": self.detail, "phase": self.phase, "heard": self.heard, "error": self.error,
                "silent": self.silent,
                "connections": [{"host": c["host"], "reason": c["reason"]} for c in self._connections],
                "diag_text": self.diag.on() and self.diag.text}

    def _ram_dir(self) -> Path:
        """The folder utterance audio passes through: under $XDG_RUNTIME_DIR, which must be in memory."""
        runtime = self._env.get("XDG_RUNTIME_DIR")
        if not runtime:
            raise HandsFreeError("Hands-free needs XDG_RUNTIME_DIR, a folder in memory for the audio it "
                                 "transcribes; it is not set.", retry=False)
        if not in_ram(Path(runtime)):
            raise HandsFreeError(f"Hands-free keeps audio in memory only, and {runtime} is on a disk.", retry=False)
        return Path(runtime) / f"nova-{self.cfg.port}" / "hear"

    def sweep(self) -> None:
        """Removes audio a crashed NOVA may have left behind; called when the core and Hands-free start."""
        with contextlib.suppress(HandsFreeError, OSError):
            shutil.rmtree(self._ram_dir(), ignore_errors=True)
            self._ram_dir().parent.rmdir()  # empty now, unless something else of NOVA's lives there

    async def _listen(self, record: list[str], log_mode: str = "ab") -> asyncio.subprocess.Process:
        """A listening process that reads `record`'s output, started and ready."""
        self.cfg.voice_dir.mkdir(parents=True, exist_ok=True)
        with (self.cfg.voice_dir / "listener.log").open(log_mode) as log:
            proc = await _spawn(
                *self._listener, str(self.cfg.voice_silence_ms), str(self.cfg.voice_sensitivity), "--", *record, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=log, env=self._env)
        try:
            line = await asyncio.wait_for(proc.stdout.readline(), READY_TIMEOUT_S)
            answer = json.loads(line) if line else {"error": "the listening process exited before it was ready"}
            if not answer.get("ready"):
                raise HandsFreeError(str(answer.get("error") or "the listening process did not start"))
        except BaseException as exc:
            _kill(proc)
            await proc.wait()
            if isinstance(exc, (asyncio.TimeoutError, ValueError)):
                raise HandsFreeError("the listening process did not get ready") from None
            raise
        return proc

    @staticmethod
    async def _read(proc: asyncio.subprocess.Process, events: _Events) -> None:
        """The process's events as (kind, when its speech started, pcm, when it came), then ("end", …)
        when the process is gone."""
        started = 0.0
        try:
            while line := await proc.stdout.readline():
                event = json.loads(line)
                if event["event"] == "ignored":
                    events.ignored(event)
                    continue
                if event["event"] in ("silent", "live"):
                    events.silent(event["event"] == "silent")
                    continue
                if event["event"] == "speech":
                    started = time.monotonic()
                pcm = await proc.stdout.readexactly(event["bytes"]) if event["event"] == "utterance" else b""
                events.put((event["event"], started, pcm, time.monotonic()), event.get("ms"))
        except (ValueError, KeyError, TypeError, asyncio.IncompleteReadError, OSError):
            pass
        events.put(("end", math.inf, b"", math.inf))

    async def _run(self) -> None:
        """Listens until switched off. When listening ends on its own (the recorder stopped, PipeWire is
        not up yet, the voice worker failed) it is started again after a wait; the state says so."""
        tries = 0
        self.state, self.detail = "starting", ""
        while True:  # while it tries again, the state stays "error" with the reason
            self.error, self.silent = "", False
            reader, began, why, retry = None, time.monotonic(), "", True
            try:
                # first: the browser's mic button and spoken answers work even when listening cannot
                await asyncio.shield(self.voice.start())  # stopping listening does not undo a Voice start
                if self.voice.state != "ready":
                    raise HandsFreeError(f"voice did not start: {self.voice.detail or self.voice.state}")
                self._ram = self._ram_dir()
                self.sweep()
                self._ram.mkdir(parents=True, exist_ok=True, mode=0o700)
                self._ram.parent.chmod(0o700)
                self._proc = await self._listen(self._record, "wb")  # the log starts afresh each time
                self._events = _Events(self._noted, self._ignored, self._silence)
                self._as, self._kept, self._diag_told = "normal", None, False
                self.tell_diag()
                reader = asyncio.create_task(self._read(self._proc, self._events))
                self.state, self.detail, self.phase = "listening", "", "listening"
                self._sound_from = time.monotonic()
                try:
                    await self._play(CHIME)  # the machine itself says that its microphone is live
                except OSError as exc:
                    self.error = f"The chime could not be played: {exc}"
                self._deaf_until = time.monotonic() + ECHO_TAIL_S
                self._ready.set()
                await self._loop()
            except Exception as exc:  # noqa: BLE001 - whatever ended listening is shown in Settings
                why, retry = str(exc) or type(exc).__name__, getattr(exc, "retry", True)
            finally:
                self.phase, self.heard = "", ""
                if reader is not None:
                    reader.cancel()
                proc, self._proc = self._proc, None
                if proc is not None:
                    _kill(proc)  # the whole group: the recorder goes with it
                    await proc.wait()
                self.sweep()
            if not retry:
                self.state, self.detail = "error", why
                self._ready.set()
                return
            if time.monotonic() - began > SETTLED_S:
                tries = 0
            wait = BACKOFF_S[min(tries, len(BACKOFF_S) - 1)]
            tries += 1
            self.state, self.detail = "error", f"{why}; retrying in {wait} s"
            self._ready.set()
            await asyncio.sleep(wait)

    # -- diagnostics: counts and labels only ---------------------------------------------------

    def _silence(self, flat: bool) -> None:
        """The listener's `silent` (the microphone went flat) or `live` (it came back). The state stays listening;
        the error says what is wrong, and is cleared only if it is still this message."""
        self.silent = flat
        if flat:
            self.error = SILENT_ERROR + (SILENT_WSL if system.is_wsl() else "")
        elif self.error.startswith(SILENT_ERROR):
            self.error = ""

    def tell_diag(self) -> None:
        """Tells the listening process whether diagnostics are on (it reports ignored stretches only then)."""
        on = self.diag.on()
        if on != self._diag_told and self._proc is not None:
            self._diag_told = on
            with contextlib.suppress(OSError):
                self._proc.stdin.write(json.dumps({"diag": on}).encode() + b"\n")

    @_quietly
    def _note(self, event: tuple, ms: int | None = None) -> dict | None:
        """A diagnostics record of an utterance, from its audio in memory; None while diagnostics are off."""
        if not self.diag.on():
            return None
        mean, peak = levels(event[2])
        return {"at": datetime.now().isoformat(timespec="seconds"), "mode": self._as, "phase": self._window,
                "speech_ms": ms if ms is not None else len(event[2]) * 1000 // 32000,
                "level_db": {"mean": mean, "peak": peak}, "clipped": clipped(event[2]), "outcome": None,
                "language": None, "no_speech_prob": None, "avg_logprob": None, "words": None,
                "wake": "none", "wake_at": "none", "near_wake": False, "vad_max": None, "bar": None}

    @_quietly
    def _ignored(self, stretch: dict) -> None:
        """The listener's loud stretch that started no utterance: counts only, as it sent them."""
        if (record := self._note(("ignored", 0.0, b"", 0.0), stretch["ms"])) is None:
            self.tell_diag()  # switched themselves off: the listener stops reporting
            return
        self.diag.add({**record, "mode": stretch["mode"], "outcome": "ignored:below-bar",
                       "level_db": {"mean": float(stretch["mean"]), "peak": float(stretch["peak"])},
                       "clipped": float(stretch["clipped"]), "vad_max": float(stretch["chance"]),
                       "bar": {"chance": float(stretch["bar"]["chance"]), "level": float(stretch["bar"]["level"])}})

    @_quietly
    def _noted(self, outcome: str, event: tuple, ms: int | None = None) -> None:
        """An utterance that ends without being transcribed."""
        if (record := self._note(event, ms)) is not None:
            self.diag.add({**record, "outcome": outcome})

    @_quietly
    def _out(self, outcome: str, held: bool = False) -> None:
        """The outcome of the utterance being handled (`held`: of the one that began the sentence)."""
        record = self._held if held else self._rec
        if held:
            self._held = None
        else:
            self._rec = None
        if record is not None:
            self.diag.add({**record, "outcome": outcome})

    @_quietly
    def _figures(self, text: str, answer: dict) -> None:
        """Whisper's figures and what the text has, as counts and labels: the text goes no further than this."""
        if self._rec is not None:
            form, where = wake_form(text)
            self._rec |= {"language": answer["language"],
                          "words": len(text.split()), "wake": form, "wake_at": where, "near_wake": near_wake(text),
                          **{key: answer.get(key) for key in ("no_speech_prob", "avg_logprob")}}
            if self.diag.text:  # with text, switched on by the owner for this session only
                self._rec["text"], self._rec["text_cut"] = shown(text)

    def _deaf(self, event: tuple) -> None:
        if event[0] == "utterance":
            self._noted("dropped:echo" if event[1] >= self._sound_from else "dropped:stale", event)

    # -- hearing ----------------------------------------------------------------------------

    async def _transcribe(self, pcm: bytes) -> tuple[str, bool] | None:
        """(text, whether it reads like noise), or None when this one utterance could not be transcribed.
        Always English. The audio is
        in a 0700 folder in memory only for as long as Whisper reads it (Voice.hear deletes it)."""
        try:
            # shielded: an exchange with the worker that is cut in the middle would leave its answer unread
            answer = await asyncio.shield(self.voice.hear(_wav(PAD + pcm + PAD), ".wav", "wav", base=self._ram,
                                                          figures=True))
        except VoiceError as exc:
            if self.voice.state != "ready":
                raise HandsFreeError(f"voice stopped: {exc}") from None
            self._out("transcribe-failed")
            return None
        text = answer["text"].strip()
        self._figures(text, answer)
        return text, noise(answer)

    async def _next(self, timeout: float | None) -> tuple:
        if self._kept is not None:
            event, self._kept = self._kept, None
            return event
        try:
            return self._events.get_nowait()
        except asyncio.QueueEmpty:
            if timeout is not None and timeout <= 0:
                raise asyncio.TimeoutError from None
            return await asyncio.wait_for(self._events.get(), timeout)

    async def _hear(self, until: float | None, known=None, music: bool = False) -> str | None:
        """The next utterance's text; None when no speech has started by `until` (a
        time.monotonic() moment). Speech that started in time is waited for until it ends. What began
        before NOVA finished its last step (a turn, its own speech) is dropped without being transcribed.
        What reads like noise is dropped like speech that is not for NOVA, unless `known(text)`: the wake
        phrase alone and a clear no are one short word, of which Whisper is often unsure, and taking a
        noise for one of them costs nothing (a chime, a cancelled read-back). A yes gets no such pass:
        Whisper can write "Yes." for a cough or the TV, and a yes carries something out.
        `music`: each utterance is a piece heard over music (`_piece`), and what is returned is the sentence
        after its wake phrase."""
        started = False
        while True:
            try:
                event = await self._next(None if started or until is None else until - time.monotonic())
            except asyncio.TimeoutError:
                return None
            kind, at, pcm, came = event
            if kind == "end":
                raise HandsFreeError("the microphone recording stopped (see voice/listener.log)")
            if at < self._deaf_until:
                self._deaf(event)
                continue
            if until is not None and at > until:
                self._kept = event  # it began after this window: whoever listens next gets it
                return None
            started = kind == "speech"
            if kind == "utterance" and at < self._tone_end:  # its pre-roll holds the chime: Whisper gets none of it
                start = came - len(pcm) / 32000
                cut = max(0, min(len(pcm), int((self._tone_end - CHIME_EARLY_S - start) * 16000) * 2))
                pcm = pcm[cut:]
                event = (kind, at, pcm, came)
            if kind == "utterance":
                self._rec = self._note(event)
                heard = await (self._piece(pcm) if music else self._transcribe(pcm))
                # the finish window is decided by when speech STARTED, never by how long Whisper took:
                # what began within finish_ms of this utterance's end belongs to the sentence
                self._more_until = came + self.cfg.voice_finish_ms / 1000
                if music:
                    if heard is not None:
                        return heard
                elif heard is not None and (not heard[1] or (known is not None and known(heard[0]))):
                    return heard[0]
                elif heard is not None:
                    self._out("dropped:noise")

    def _fixed(self, text: str) -> commands.Command | None:
        return commands.fixed(text, chat.skill_names(self.deps.db), True) if text else None

    def _control(self, text: str) -> bool:
        """The whole text is one of the player's controls: no free text that lyrics could be glued to."""
        said = self._fixed(text)
        return said is not None and said.kind == "play" and said.fields.get("action") != "play"

    async def _piece(self, pcm: bytes) -> str | None:
        """The sentence after the wake phrase for a piece heard while music plays; None
        when it has none. The words after the phrase are the sentence only when they are exactly one of the
        player's controls ("next", "volume 30"): anything else may have lyrics glued to it, so the sentence is
        "" (NOVA chimes and takes the next utterance, in the quiet room). The noise figures judge the whole
        piece, which is mostly the music, so they do not stop a wake."""
        heard = await self._transcribe(pcm)
        if heard is None:
            return None
        sentence = wake_in(heard[0], self._fixed)
        if sentence is None:
            self._out("dropped:empty" if not heard[0] else "dropped:no-wake")
            return None  # the text is gone with this call
        return sentence if self._control(sentence) else ""

    async def _reply(self, wait: float) -> str | None:
        """The next utterance with words in it, started within `wait` seconds."""
        until = time.monotonic() + wait
        self._window = "reply-window"
        while True:
            heard = await self._hear(until, is_no)
            if heard is None or heard:
                return heard
            self._out("dropped:empty")

    async def _finish(self, sentence: str) -> str:
        """The finish window: people pause mid-sentence. Speech that started within finish_ms of the end of
        the last utterance is waited for and appended; anything that started later is a fresh utterance.
        After FINISH_MAX_S or FINISH_MAX_CHARS the sentence is taken as it is."""
        began = time.monotonic()
        self._window = "finish-window"
        while True:
            self.heard = sentence
            if time.monotonic() - began > FINISH_MAX_S or len(sentence) >= FINISH_MAX_CHARS:
                return sentence
            more = await self._hear(self._more_until)
            if more is None:
                return sentence
            self._out("continued" if more else "dropped:empty")
            if more:
                # Whisper ends each piece with a full stop; the pause was not the end of the sentence
                sentence = f"{sentence.rstrip('.…')} {more}".strip()

    async def _music(self) -> bool:
        player = self.deps.player
        try:
            return player is not None and (await player.status())["state"] in ("playing", "loading")
        except Exception:  # noqa: BLE001  (a player in trouble never ends listening)
            return False

    async def _mode(self, mode: str) -> None:
        """What counts as speech: "raised" while NOVA speaks, "music" while music plays (short pieces), else
        "normal" (listenworker.MODES)."""
        if mode != self._as and self._proc is not None:
            self._as = mode
            with contextlib.suppress(OSError):
                self._proc.stdin.write(json.dumps({"mode": mode}).encode() + b"\n")
                await self._proc.stdin.drain()

    async def _follow_music(self) -> bool:
        """Music that sounds during a turn (NOVA could only turn it down, it is loading, or it was started
        again elsewhere) makes speech count only when louder, until the turn is over."""
        music = await self._music()
        await self._mode(("raised" if self._turning else "music") if music else "normal")
        return music

    async def _hush(self) -> None:
        """Pauses the player, from the wake phrase until the turn is over (`_unhush`), so that nothing
        but the owner can answer a "Go ahead?". A player that cannot be paused is turned down."""
        player = self.deps.player
        if player is None or self._paused or self._lowered is not None:
            return
        try:
            if (await player.status())["state"] != "playing":
                return
            did = await player.control("pause")
            if did.status == "ok" and did.changed:
                self._paused = True
                return
            before = player.volume
            await player.control("volume", min(before, max(DUCK_MIN, round(before * DUCK))))
            self._lowered = before
        except Exception:  # noqa: BLE001  (a player in trouble never ends listening)
            pass

    async def _unhush(self) -> None:
        """Resumes the player if NOVA paused it and gives it its volume back; on every way out."""
        paused, lowered, self._paused, self._lowered = self._paused, self._lowered, False, None
        try:
            if paused:
                await self.deps.player.control("resume")
            if lowered is not None:
                await self.deps.player.control("volume", lowered)
        except Exception:  # noqa: BLE001
            pass

    async def _loop(self) -> None:
        while True:
            self.phase, self.heard, self._window = "listening", "", "listening"
            self.tell_diag()  # after diagnostics switched themselves off, too
            if (text := self.diag.on() and self.diag.text) != self._text_said:  # nobody listens in unheard
                self._text_said = text
                await self._speak(f"Diagnostics with text are {'on' if text else 'off'}.")
            music = await self._follow_music()
            if music:
                first = sentence = await self._hear(time.monotonic() + MUSIC_POLL_S, music=True)
            else:
                first = await self._hear(time.monotonic() + MUSIC_POLL_S, lambda text: wake(text) == "")
                sentence = wake(first) if first is not None else None
            if sentence is None:
                if first is not None:
                    self._out("dropped:empty" if not first else "dropped:no-wake")
                continue  # not for NOVA: the text is gone with this loop turn
            self._held, self._rec = self._rec, None
            self.phase, self.error = "heard", ""
            try:
                await self._hush()
                self._turning = True
                if music:  # whatever began before the pause took effect is the music's
                    self._deaf_until, self._sound_from = time.monotonic(), math.inf
                await self._follow_music()
                if not music:  # over music the sentence is a whole command or "": nothing is appended
                    sentence = await self._finish(sentence)
                if not sentence:  # the wake phrase alone
                    self._out("woke:bare", held=True)
                    self.phase, self._window, self._sound_from = "heard", "yes-window", time.monotonic()
                    try:  # a chime, not a spoken "Yes?": the owner starts the sentence at once
                        await self._play(REPLY_TONE)
                    except OSError as exc:  # the window opens with or without it
                        self.error = f"The chime could not be played: {exc}"
                    # the listener's bar is not raised for the chime; only detections of the chime itself are dropped
                    self._tone_end = time.monotonic()
                    self._deaf_until = max(self._sound_from, self._tone_end - CHIME_EARLY_S)
                    await self._follow_music()
                    until = time.monotonic() + ASK_S
                    while True:  # the wake phrase said again alone is not the sentence: keep waiting
                        asked = await self._hear(until)
                        if asked is None or (asked and wake(asked) != ""):
                            break
                        self._out("woke:bare" if asked else "dropped:empty")
                    if asked is None:
                        continue
                    self._held, self._rec = self._rec, None
                    sentence = await self._finish(unwake(asked))
                self._out("sentence", held=True)
                await self._converse(sentence)
            finally:
                self._turning = False
                await self._unhush()

    # -- acting -----------------------------------------------------------------------------

    def _conversation(self) -> str:
        """Today's "Voice <date>" conversation: where the owner reads what was heard and done."""
        db = self.deps.db
        title = f"Voice {date.today().isoformat()}"
        row = db.execute("SELECT id FROM conversations WHERE title = ? ORDER BY created_at LIMIT 1", (title,)).fetchone()
        if row:
            return row["id"]
        new_id, now = str(uuid.uuid4()), chat._now()
        db.execute("INSERT INTO conversations(id, title, created_at, updated_at) VALUES (?,?,?,?)",
                   (new_id, title, now, now))
        db.commit()
        return new_id

    async def _owners_player(self, action: str) -> None:
        """The owner's own command changed the player during the turn: NOVA does not undo it afterwards.
        Playback that the command started is paused again only while NOVA speaks its answer."""
        if action in ("louder", "quieter", "volume"):
            self._lowered = None
            return
        self._paused, self._lowered = False, None
        if action not in ("pause", "stop"):
            await self._hush()

    async def _turn(self, conversation: str, sentence: str, say: asyncio.Queue) -> None:
        """The sentence through the same turn as a typed one. The answer goes into `say` sentence by
        sentence while it is still being made, then None."""
        self.phase, self.heard, self._stage = "thinking", sentence, "sorting"

        def acting() -> None:
            self._stage = "acting"

        commands.ON_ACTING.set(acting)  # called immediately before the turn's first side effect
        db = self.deps.db
        last = db.execute("SELECT coalesce(max(id), 0) FROM turns").fetchone()[0]
        # this turn's connections stay out of the log `nova drill` and preflight read; status() shows them
        self._connections = own_log()
        answer, said = "", 0

        def out(done: bool = False) -> None:
            nonlocal said
            for chunk in speakable(answer, said, done):
                said += 1
                say.put_nowait(chunk)

        try:
            extra = ""
            try:
                async for name, data in chat.run_turn(self.deps, conversation, sentence, voice=True):
                    if name == "route" and data.get("route") in ("chat", "smalltalk") and self._stage == "sorting":
                        self._stage = "answering"  # nothing is carried out: only an answer is made
                    elif name == "token":
                        answer += data["text"]
                        out()
                    elif name == "error":  # said after whatever was already spoken, never instead of it
                        extra = f"That did not work: {data['message']}"
                    elif name == "receipt" and data.get("kind") == "play":
                        await self._owners_player(data.get("action"))
            except Exception as exc:  # noqa: BLE001  (one bad turn must not end listening; it may have happened in part)
                extra = f"Something failed ({type(exc).__name__}); check NOVA before repeating."
            out(done=True)
            for chunk in sentences(extra):
                say.put_nowait(chunk)
        finally:
            db.execute("UPDATE turns SET timings = json_set(timings, '$.voice', 1) WHERE conversation_id = ? AND id > ?",
                       (conversation, last))
            db.commit()
            say.put_nowait(None)

    async def _converse(self, sentence: str) -> None:
        """One spoken turn, and the turn that answers its "Go ahead?"."""
        conversation = self._conversation()
        try:
            while True:
                say: asyncio.Queue = asyncio.Queue()
                turn = asyncio.create_task(self._turn(conversation, sentence, say))
                spoken = "stopped"
                try:
                    spoken = await self._speak(say)  # speaks while the answer is still being made
                finally:
                    # "stop" (or switching off) ends a turn that is still being sorted or answered, as the
                    # page's Stop does. One that has begun to carry something out is never cut: it finishes
                    # and is recorded with what happened.
                    if spoken == "stopped" and self._stage != "acting":
                        turn.cancel()
                    await asyncio.gather(turn, return_exceptions=True)
                if not commands.needs_yes(self.deps.pending.get(conversation)):
                    return  # nothing waits, or only "Which one …?": the owner answers that with the wake phrase
                if spoken != "whole":
                    return  # the owner did not hear all of "Go ahead?": no reply window, and nothing stays armed
                self.phase = "listening"
                self._sound_from = time.monotonic()
                with contextlib.suppress(OSError):  # the window opens with or without its tone
                    await self._play(REPLY_TONE)  # "speak now": what was said before it is not a reply
                # on purpose: speech that starts during the tone or in the echo tail after it is ignored
                self._deaf_until = time.monotonic() + ECHO_TAIL_S
                reply = await self._reply(REPLY_S)  # no wake phrase needed
                said = clear_reply(reply) if reply else None
                if reply:
                    self._out("reply:unclear" if said is None else "reply:no" if said in CLEAR_NO else "reply:yes")
                if said is None:
                    # silence, a stop word, or anything that is not a clear yes or no: it is not acted on,
                    # not stored and not shown, and what waited is dropped. The conversation says only
                    # that nothing clear came, in NOVA's own words.
                    self.deps.pending.pop(conversation, None)
                    left = "Leaving that."
                    chat._record(self.deps.db, conversation, "left", "(no clear answer)", left, [], {"voice": 1},
                                 None, "ok")
                    await self._speak(left)
                    return
                sentence = said
        finally:  # switched off or broken off in the middle: nothing stays armed
            if commands.needs_yes(self.deps.pending.get(conversation)):
                self.deps.pending.pop(conversation, None)

    # -- speaking ---------------------------------------------------------------------------

    async def _play(self, wav: bytes) -> None:
        work = self.voice._tmp()  # NOVA's own voice, never anything heard
        try:
            (work / "say.wav").write_bytes(wav)
            proc = await _spawn(
                *self._play_command, str(work / "say.wav"), stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, env=self._env)
            try:
                if await proc.wait():
                    raise OSError(f"{self._play_command[0]} failed ({proc.returncode})")
            finally:
                if proc.returncode is None:  # interrupted: the sound ends now
                    _kill(proc)
                    await proc.wait()
        finally:
            shutil.rmtree(work, ignore_errors=True)

    async def _play_all(self, say: asyncio.Queue) -> None:
        """Plays the sentences `say` hands over, in order, until its None. The next one is fetched from
        the voice worker while this one plays, and no more than that: after a "stop" the worker is free
        for what is said next. (The one being fetched is not cut: that would leave its answer unread.)"""
        ready: asyncio.Queue = asyncio.Queue()
        slots = asyncio.Semaphore(2)  # the sentence being played and the one after it

        async def fetch() -> None:
            while True:
                await slots.acquire()
                if (chunk := await say.get()) is None:
                    break
                task = asyncio.create_task(self.voice.speak(chunk))
                task.add_done_callback(lambda t: t.cancelled() or t.exception())
                ready.put_nowait((chunk, task))
            ready.put_nowait(None)

        fetching = asyncio.create_task(fetch())
        try:
            while (item := await ready.get()) is not None:
                wav = await asyncio.shield(item[1])
                self.phase = "speaking"
                self._saying = (_words(item[0]), time.monotonic())
                await self._play(wav)
                slots.release()
        finally:
            fetching.cancel()

    def _echo(self, text: str, at: float) -> bool:
        """The utterance is the microphone hearing the sentence NOVA is playing: it began while that
        sentence played and reads almost like it."""
        saying, since = self._saying
        return at >= since and difflib.SequenceMatcher(None, _words(text), saying).ratio() >= SAME

    async def _stop_heard(self) -> None:
        """Returns when a stop word is heard. Nothing else heard while NOVA speaks is acted on. A reply
        that has the word in it does not stand in the way: only NOVA's own sentence, heard back, is not
        taken for the owner."""
        while True:
            kind, at, pcm, _came = await self._events.get()
            if kind == "end":
                raise HandsFreeError("the microphone recording stopped (see voice/listener.log)")
            if kind != "utterance":
                continue
            if at < self._deaf_until:  # began before the pause: the music's
                self._deaf((kind, at, pcm, _came))
                continue
            self._rec = self._note((kind, at, pcm, _came))
            heard = await self._transcribe(pcm)
            if heard and is_stop(heard[0]) and not self._echo(heard[0], at):
                self._out("stop")
                return
            if heard:
                self._out("dropped:echo" if self._echo(heard[0], at) else "dropped:not-stop")

    async def _speak(self, what: str | asyncio.Queue) -> str:
        """Speaks through the speakers while listening for "stop": a text, or the sentences of an answer
        as `_turn` hands them over. Returns "whole" when all of it was played, "stopped" when a stop word
        cut it, "failed" when it could not be spoken (that does not undo the turn: `error` says why)."""
        say = what
        if isinstance(what, str):
            say = asyncio.Queue()
            for chunk in [*sentences(what), None]:
                say.put_nowait(chunk)
            self.phase = "speaking"
        self._saying, self._window, self._sound_from = ("", math.inf), "speaking", time.monotonic()
        await self._mode("raised")
        speaking = asyncio.create_task(self._play_all(say))
        watching = asyncio.create_task(self._stop_heard())
        try:
            await asyncio.wait({speaking, watching}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (speaking, watching):
                task.cancel()
            await asyncio.gather(speaking, watching, return_exceptions=True)
            self._saying, self._rec = ("", math.inf), None  # a record cut off with the speech says nothing
            self._deaf_until = time.monotonic() + ECHO_TAIL_S
        if not watching.cancelled() and watching.exception():
            raise watching.exception()
        spoken = "stopped" if speaking.cancelled() else "whole"
        if not speaking.cancelled() and speaking.exception():
            exc = speaking.exception()
            if not isinstance(exc, (VoiceError, OSError)):
                raise exc
            self.error, spoken = f"The reply could not be spoken: {exc}", "failed"
        await self._follow_music()
        return spoken

    # -- preflight --------------------------------------------------------------------------

    async def check(self) -> dict:
        """NOVA's own voice saying CHECK_SENTENCE, fed to a second listening process in place of the
        microphone: {"wake": bool, "sentence": str, "heard": str}. No microphone, no turn."""
        if self.state != "listening":
            raise VoiceError({"off": "Hands-free is off.", "starting": "Hands-free is still starting."}.get(
                self.state, f"Hands-free is not listening: {self.detail}"), 409)
        clip = await self.voice.speak(CHECK_SENTENCE)
        work = self.voice._tmp()
        events = _Events()
        try:
            (work / "clip.wav").write_bytes(clip)
            proc = await self._listen(["ffmpeg", "-nostdin", "-v", "error", "-i", str(work / "clip.wav"), "-af",
                                       "apad=pad_dur=2", "-f", "s16le", "-ac", "1", "-ar", "16000", "-"])
            try:
                await asyncio.wait_for(self._read(proc, events), READY_TIMEOUT_S)
            finally:
                _kill(proc)
                await proc.wait()
        finally:
            shutil.rmtree(work, ignore_errors=True)
        texts = []
        while not events.empty():
            kind, _at, pcm, _came = events.get_nowait()
            if kind == "utterance":
                texts.append((await self.voice.hear(_wav(PAD + pcm + PAD), ".wav", "wav", base=self._ram))["text"].strip())
        heard = " ".join(texts)
        sentence = wake(heard)
        return {"wake": sentence is not None, "sentence": sentence or "", "heard": heard}
