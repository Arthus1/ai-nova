"""Hands-free (phase 3): the wake phrase, the finish window, read-back, interrupt, the music and the switch.

Nothing here touches a microphone, a speaker or a speech model: the listening process, the voice worker
and pw-play are stand-ins (fake_listener.py, fake_voice_worker.py, fake_pwplay.py). Only the bundled
speech detector is loaded once, on silence.
"""

import asyncio
import base64
import json
import math
import os
import re
import struct
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nova import backlog, commands, handsfree, home, runs
from nova.api import create_app
from nova.config import load_config
from nova.handsfree import (CHIME, REPLY_TONE, HandsFree, _Events, clear_reply, in_ram, is_stop, noise, sentences,
                            unwake, wake, wake_in)
from nova.listenworker import FRAME, OVERLAP_FRAMES, RATE, Segmenter
from nova.player import Did
from nova.preflight import hands_free_check
from nova.voice import Voice

from nova.chat import run_turn

from test_chat import FakeBrain, make_deps
from test_commands import FakeJev, alive, backlog_items, home_deps, jev_says

HERE = Path(__file__).parent
WORKER = [sys.executable, str(HERE / "fake_voice_worker.py")]
SECRET = "xylophone"  # a word only ever spoken without the wake phrase


# -- the wake phrase ----------------------------------------------------------------------

@pytest.mark.parametrize("text,sentence", [
    ("Hey NOVA, add buy milk to my todo list.", "add buy milk to my todo list."),
    ("Hey Nova add buy milk", "add buy milk"),
    ("OK NOVA, what is two plus two?", "what is two plus two?"),
    ("Okay, Nova. What time is it?", "What time is it?"),
    ("Nova, pause", "pause"),
    ("Ok, Novo.", ""),
    ("Novo, what time is it?", "what time is it?"),
    ("Hey, Nova, add milk", "add milk"),
    ("Nova, is Nova Scotia cold?", "is Nova Scotia cold?"),
    ("Nova turn on the light", "turn on the light"),
    ("Nova, turn on the light", "turn on the light"),
    ("Hey NOVA, hey NOVA, what time is it", "what time is it"),
    ("Nova. Hey Nova.", ""),
    (" hey nova ", ""),
    ("NOVA.", ""),
    # "Noah" is Whisper often writes NOVA as "Noah" for accented speech: only behind hey / OK
    ("Hey Noah, what time is it?", "what time is it?"), ("OK Noah turn on the light", "turn on the light"),
    ("Hey, Noah.", ""), ("Hey Noah, hey Nova, add milk", "add milk"),
])
def test_the_wake_phrase_is_stripped(text, sentence):
    assert wake(text) == sentence


@pytest.mark.parametrize("text", [
    "add buy milk to my todo list", "I told Nova about it", "what is a supernova", "Novak called",
    "hey there", "ok", "no, a different one", "innovation day", "", "Hey, no way.",
    "Nowa lista zakupów jest na stole", "Novo is a town", "Okay, no more.", "Fajnowa dodaj chleb",
    "Nova's plan is ready", "Nova’s plan is ready", "Nova-poshta called", "Hey Nova's friend",
    "Nova–Poshta called", "Nova—the star—exploded",
    "Noah, what time is it?", "Noah called", "I told hey Noah", "Hey Noah's friend", "Hey Noahs ark",
    "Okej, nowa wersja jest gotowa", "Hej nowa lista", "Nova Scotia is cold in winter", "Nova Poshta przyjechała",
    # NOVA hears English only (2026-11-27): the Polish wake forms are gone
    "Hej Nova, dodaj mleko", "Okej nowa, dodaj mleko", "OK nowa", "Nowa, która godzina?", "Hej, Noah.",
])
def test_anything_else_is_not_for_nova(text):
    assert wake(text) is None


@pytest.mark.parametrize("text,stop", [
    ("Stop.", True), ("stop!", True), ("Wait", True), ("Nova, stop.", True), ("Hey NOVA, stop.", True),
    ("Hey NOVA, stop the music", False), ("stop the music", False), ("don't stop", False), ("", False),
    ("Cicho.", False), ("Przestań!", False),  # English only
])
def test_stop_words_are_the_whole_utterance(text, stop):
    assert is_stop(text) is stop


@pytest.mark.parametrize("text,sentence", [
    ("I walk alone tonight hey NOVA, stop the music", "stop the music"),
    ("la la la la. OK Nova, what time is it?", "what time is it?"),
    ("dancing in the dark. Nova, next.", "next."),
    ("dancing in the dark Nova volume 30", "volume 30"),
    ("shine on like a nova in the sky", None),        # lyrics about a nova
    ("supernova girl, hey novas", None),
    ("the nova, the star of the night", None),        # a bare NOVA before words that are no command
    ("blah blah hey nova", ""),                       # cut after the phrase
    ("dancing Nova, play the song despacito", None),  # bare: only the player's controls, not a play with words
    ("dancing Nova, add buy milk to my todo list", None),
    ("dancing Nova, what's playing?", "what's playing?"),
    ("dancing hey Nova, add buy milk to my todo list", "add buy milk to my todo list"),
    ("la la la hey Noah, stop the music", "stop the music"),
    ("dancing Noah, next.", None),                    # a bare Noah is a name, never the wake phrase
    ("dancing hey Nova next baby baby", "next baby baby"),  # a wake; what follows is no command (the chime)
])
def test_over_music_the_wake_phrase_may_be_anywhere(text, sentence):
    assert wake_in(text, lambda rest: commands.fixed(rest, set(), True)) == sentence


def test_a_repeated_wake_phrase_is_stripped_unless_nothing_is_left():
    assert unwake("Hey Nova, what time is it?") == "what time is it?"
    assert unwake("what time is it?") == "what time is it?" and unwake("Nova.") == "Nova."


@pytest.mark.parametrize("text,reply", [
    ("Yes.", "yes"), ("confirm", "confirm"), ("Hey Nova, yes", "yes"), ("No.", "no"), ("Cancel.", "cancel"),
    # what Whisper really writes for a spoken yes or no
    ("yes.", "yes"), ("Yes!", "yes"), ("Yeah.", "yes"), ("yeah", "yes"), ("Yep.", "yes"),
    ("no.", "no"), ("Nope.", "no"),
    # English only by voice, both ways (typed chat still takes them)
    ("Tak!", None), ("Potwierdzam.", None), ("Nie", None), ("anuluj", None),
    # loose words are a yes when typed; by voice they are too easy to overhear
    ("ok", None), ("sure", None), ("go ahead", None), ("go", None), ("start", None), ("please", None),
    ("okay", None), ("dobrze", None), ("jasne", None), ("yes please", None), ("yes yes", None), ("stop", None), ("", None),
    ("yes, and add milk to my list", None),
])
def test_only_a_clear_yes_or_no_is_a_reply_by_voice(text, reply):
    assert clear_reply(text) == reply


def test_in_ram_reads_the_mount_table(tmp_path):
    mounts = "/dev/sda2 / xfs rw 0 0\ntmpfs /run/user/1000 tmpfs rw 0 0\n/dev/sdb1 /run/user/1000/disk ext4 rw 0 0\n"
    assert in_ram(Path("/run/user/1000"), mounts) and in_ram(Path("/run/user/1000/nova-4700/hear"), mounts)
    assert not in_ram(Path("/home/tester/run"), mounts) and not in_ram(Path("/run/user/1000/disk/x"), mounts)
    assert in_ram(Path("/x"), "none /x ramfs rw 0 0\n") and not in_ram(Path("/x"), "")


def test_at_most_three_utterances_wait_and_the_oldest_go():
    events = _Events()
    for i in range(5):
        events.put(("speech", float(i), b"", float(i)))
        events.put(("utterance", float(i), bytes([i]), float(i)))
    waiting = []
    while not events.empty():
        waiting.append(events.get_nowait())
    assert [e[2] for e in waiting if e[0] == "utterance"] == [b"\x02", b"\x03", b"\x04"]


def test_starts_and_noises_older_than_an_utterance_are_dropped():
    events = _Events()
    for kind in ("speech", "dropped", "speech"):
        events.put((kind, 1.0, b"", 1.0))
    events.put(("utterance", 1.0, b"a", 2.0))
    events.put(("speech", 3.0, b"", 3.0))  # newer: speech that is under way
    kinds = []
    while not events.empty():
        kinds.append(events.get_nowait()[0])
    assert kinds == ["utterance", "speech"]


STREAMED = [
    "The vault holds forty notes about the garden. Yes. It was last changed on Monday evening! Is that what you expected?",
    "Here is the plan for today:\n1. Read the guide carefully first.\n2. Then run `nova start` in your shell.\n3. Done.",
    "It needs about 3.5 GB of memory, e.g. on this machine. See https://example.org/a.b/c for more. Dr. Nowak agrees.",
    "Notatki o ogrodzie są w trzech miejscach.\nZnajdziesz je wszystkie w Brainie… Czy mam je otworzyć? Tak.",
    "## Plan\n- **First** read the [guide](https://x.y/z) carefully.\n- Then rest.\n\nThat is all there is to it. Ok.",
    "Yes.", "Start a run: tidy my downloads. Go ahead?", "",
]


@pytest.mark.parametrize("text", STREAMED)
@pytest.mark.parametrize("step", [1, 3, 7, 1000])
def test_a_streamed_answer_is_spoken_in_the_same_chunks_as_a_whole_one(text, step):
    said = []
    for end in range(step, len(text) + step, step):
        said += handsfree.speakable(text[:end], len(said))
        assert said == sentences(text)[:len(said)]  # nothing said early is ever taken back
    said += handsfree.speakable(text, len(said), done=True)
    assert said == sentences(text)


def test_a_list_marker_is_never_read_aloud():
    text = "Here is the plan for today:\n1. Read the guide carefully first.\n2"
    assert handsfree.speakable(text + ".", 0) == ["Here is the plan for today:"]  # "2." waits for its line
    assert not any(c.strip(" .").isdigit() for c in sentences(text + ". Then run it in your shell."))


def test_sentences_follow_the_ui_rule():
    # the same cases as ui/src/lib/voice.test.ts
    text = ("The vault holds forty notes about the garden. Yes. It was last changed on Monday evening! "
            "Is that what you expected to see?")
    assert sentences(text) == ["The vault holds forty notes about the garden.",
                               "Yes. It was last changed on Monday evening!", "Is that what you expected to see?"]
    assert sentences("The model needs about 0.9 GB of memory while it is on.") == [
        "The model needs about 0.9 GB of memory while it is on."]
    assert sentences("## Plan\n- **First** read the [guide](https://x.y/z) carefully.\n"
                     "1. Then run `nova start` in _your_ shell.") == [
        "Plan First read the guide carefully.", "Then run nova start in your shell."]
    assert sentences("  \n\n ") == []
    assert sentences("Yes?") == ["Yes?"]
    assert sentences("Added to your todo list ✅ 🎉: kupić chleb 👍🏽.") == ["Added to your todo list : kupić chleb ."]


# -- cutting the microphone into utterances -------------------------------------------------

def frames(segmenter, pattern):
    """Feed one frame per character: "#" speech, "." quiet. The events that came out."""
    return [e for e in (segmenter.feed(bytes([i % 256]) * 2, ch == "#") for i, ch in enumerate(pattern)) if e]


def ms(n):
    return round(n * RATE / 1000 / FRAME)


def test_an_utterance_ends_after_the_silence_and_keeps_a_pause_inside():
    s = Segmenter(700)
    events = frames(s, "." * 20 + "#" * ms(500) + "." * ms(600) + "#" * ms(400) + "." * ms(700))
    assert [e[0] for e in events] == ["speech", "utterance"]  # a 600 ms pause did not end it
    lead = 8
    assert len(events[1][1]) == 2 * (lead + ms(500) + ms(600) + ms(400) + ms(700))
    assert frames(s, "." * 5) == [] and s.frames is None


def test_two_utterances_when_the_pause_is_longer_than_the_silence():
    events = frames(Segmenter(700), "#" * ms(500) + "." * ms(1500) + "#" * ms(500) + "." * ms(800))
    assert [e[0] for e in events] == ["speech", "utterance", "speech", "utterance"]


def test_a_noise_under_300_ms_is_dropped():
    # with its length: the whole utterance (250 ms of speech and the 700 ms of silence that ended it), as for any other
    assert frames(Segmenter(700), "#" * ms(250) + "." * ms(800)) == [("speech",), ("dropped", (ms(250) + 22) * 32)]


def test_a_short_word_with_a_dip_in_it_counts_from_its_first_to_its_last_speech_frame():
    # "stop": a burst, the closed "p", a tail; each part is under 300 ms, the word is not
    assert [e[0] for e in frames(Segmenter(700), "#" * ms(160) + "." * ms(100) + "#" * ms(100) + "." * ms(800))] == [
        "speech", "utterance"]


def test_an_utterance_is_cut_at_thirty_seconds():
    events = frames(Segmenter(700), "#" * (ms(30000) + 50))
    assert [e[0] for e in events] == ["speech", "utterance", "speech"]
    assert len(events[1][1]) == 2 * (30 * RATE // FRAME)


def test_while_music_plays_a_piece_is_cut_at_six_seconds_and_the_next_starts_with_its_end():
    s = Segmenter(700)
    s.music = True
    pattern = "#" * (ms(6000) * 2 + 10)
    feed = [bytes([i % 256]) * 2 for i in range(len(pattern))]
    events = [e for e in (s.feed(f, True) for f in feed) if e]
    assert [e[0] for e in events] == ["speech", "utterance", "speech", "utterance", "speech"]
    piece = 6 * RATE // FRAME
    assert events[1][1] == b"".join(feed[:piece])
    # the second piece repeats the first one's last OVERLAP_FRAMES (a phrase on the cut is whole in one)
    assert events[3][1] == b"".join(feed[piece - OVERLAP_FRAMES:piece + piece - OVERLAP_FRAMES])
    s.music = False  # the room is quiet again: back to the silence and the thirty seconds
    assert frames(s, "#" * ms(7000))[1:] == [] and len(s.frames) > piece


def test_after_a_cut_the_overlap_is_not_kept_as_lead_in_for_a_later_utterance():
    s = Segmenter(700)
    s.music = True
    frames(s, "#" * (6 * RATE // FRAME))  # cut: the overlap waits for the next frame
    s.music = False
    pattern = "." * 31 + "#" * ms(500) + "." * ms(800)
    usual = frames(Segmenter(700), pattern)[1][1]
    assert len(frames(s, pattern)[1][1]) == len(usual)  # the usual LEAD_FRAMES in front, not the overlap


def test_the_stream_ending_closes_the_utterance():
    s = Segmenter(700)
    frames(s, "#" * ms(500))
    assert s.end()[0] == "utterance" and s.end() is None


def test_the_listening_process_hears_nothing_in_silence(tmp_path):
    """The real process and the bundled detector, fed a second of silence in place of the microphone."""
    quiet = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(bytes(32000))"]
    done = subprocess.run([sys.executable, "-m", "nova.listenworker", "700", "--", *quiet],
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    assert [json.loads(line) for line in done.stdout.splitlines()] == [{"ready": True}, {"event": "end"}]


def test_the_listening_process_reports_a_microphone_that_delivers_digital_silence():
    """Flat frames (every sample the same) for SILENT_S seconds: one `silent`; one `live` when it varies again.
    A quiet room is not flat: its samples differ."""
    def events(script):  # stdin stays open until the end: closing it tells the process the core is gone
        proc = subprocess.Popen([sys.executable, "-m", "nova.listenworker", "700", "--", sys.executable, "-c", script],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            found = [json.loads(line) for line in iter(proc.stdout.readline, b"")]
        finally:
            proc.stdin.close()
            proc.wait(timeout=60)
        return found

    flat, quiet = "bytes(2 * 16000 * 4)", "bytes([1, 0, 255, 255]) * 8000"  # 4 s; 0.5 s of about -90 dBFS
    assert events(f"import sys; w = sys.stdout.buffer.write; w({flat}); w({quiet}); w({flat})") == [
        {"ready": True}, {"event": "silent"}, {"event": "live"}, {"event": "silent"}, {"event": "end"}]
    assert events("import sys; sys.stdout.buffer.write(bytes([1, 0, 255, 255]) * 48000)") == [
        {"ready": True}, {"event": "end"}]


def test_the_microphone_is_recorded_raw():
    # without --raw, pw-record writes a Sun .au file to stdout: big-endian samples, which sound like noise
    assert handsfree.RECORD[:2] == ["pw-record", "--raw"] and handsfree.RECORD[-1] == "-"


def test_a_recorder_that_is_missing_is_said(tmp_path):
    done = subprocess.run([sys.executable, "-m", "nova.listenworker", "700", "--", str(tmp_path / "no-pw-record")],
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    answer = json.loads(done.stdout)
    assert answer["ready"] is False and "FileNotFoundError" in answer["error"]


# -- config and the switch -----------------------------------------------------------------

def test_config_and_the_saved_switch(tmp_path, cfg):
    assert (cfg.voice_hands_free, cfg.voice_silence_ms, cfg.voice_finish_ms) == (False, 700, 900)
    path = tmp_path / "n.toml"
    path.write_text("[voice]\nhands_free = true\nsilence_ms = 500\nfinish_ms = 1200\n")
    loaded = load_config(path)
    assert (loaded.voice_hands_free, loaded.voice_silence_ms, loaded.voice_finish_ms) == (True, 500, 1200)
    path.write_text("[voice]\nfinish_ms = 0\n")
    with pytest.raises(ValueError):
        load_config(path)
    assert cfg.voice_sensitivity == 0.3
    path.write_text("[voice]\nsensitivity = 0.45\n")
    assert load_config(path).voice_sensitivity == 0.45
    path.write_text("[voice]\nsensitivity = 0.2\n")
    assert load_config(path).voice_sensitivity == 0.2  # the lowest: 0.2 - STAY still ends an utterance on silence
    for bad in ("1.5", "0", "0.15", "true", '"0.3"'):
        path.write_text(f"[voice]\nsensitivity = {bad}\n")
        with pytest.raises(ValueError):
            load_config(path)
    assert handsfree.wanted(cfg) is False and handsfree.wanted(replace(cfg, voice_hands_free=True)) is True
    assert handsfree.wanted(replace(cfg, voice_enabled=True)) is True  # one switch: either old key turns it on
    handsfree.save(cfg, True)
    assert handsfree.wanted(cfg) is True
    handsfree.save(cfg, False)
    assert handsfree.wanted(replace(cfg, voice_hands_free=True, voice_enabled=True)) is False  # the switch wins


@pytest.mark.parametrize("voice_on,listening_saved,on", [
    (False, False, False), (False, True, True), (True, False, False), (True, True, True),  # a saved off wins
])
def test_the_old_switches_become_one_without_switching_the_microphone_on_for_nobody(cfg, voice_on, listening_saved,
                                                                                     on):
    """Voice was [voice] enabled (it was never saved); Hands-free was saved in handsfree.json."""
    cfg = replace(cfg, voice_enabled=voice_on)
    cfg.voice_dir.mkdir(parents=True)
    (cfg.voice_dir / "handsfree.json").write_text(json.dumps({"enabled": listening_saved}))
    assert handsfree.wanted(cfg) is on
    assert handsfree.wanted(replace(cfg, voice_hands_free=True)) is on  # a saved Hands-free choice won over its default
    handsfree.save(cfg, not on)  # from now on the one switch decides
    assert handsfree.wanted(cfg) is (not on)
    (cfg.voice_dir / "voice.json").unlink()
    (cfg.voice_dir / "handsfree.json").unlink()
    assert handsfree.wanted(cfg) is voice_on  # nothing saved: the config decides


async def test_switching_off_while_a_start_waits_does_not_hang_it(room, monkeypatch):
    monkeypatch.setenv("FAKE_VOICE_SLEEP", "30")
    r = room()
    starting = asyncio.create_task(r.hf.start())  # another client's "on", still waiting for the worker
    await asyncio.sleep(0.5)
    assert not starting.done()
    await r.hf.stop()  # "off" from this one
    await asyncio.wait_for(starting, 2)
    assert r.hf.status()["state"] == "off" and r.hf._proc is None


# -- the loop, on stand-ins ----------------------------------------------------------------

class Room:
    """Hands-free on stand-ins: `say()` is someone speaking into the microphone."""

    def __init__(self, cfg, tmp_path, monkeypatch, brain=None, player=None, play=None, listener=None, deps=None,
                 env=None):
        self.feed, self.raised = tmp_path / "feed.jsonl", tmp_path / "raised.jsonl"
        self.played, self.spoken_file = tmp_path / "played.log", tmp_path / "spoken.log"
        self.feed.write_text("")
        monkeypatch.setenv("FAKE_VOICE_ECHO", "1")
        monkeypatch.setenv("FAKE_VOICE_PATHS", str(tmp_path / "heard-paths.log"))
        monkeypatch.setattr(handsfree, "ECHO_TAIL_S", 0.1)
        monkeypatch.setattr(handsfree, "BACKOFF_S", (0.2,))
        monkeypatch.setattr(handsfree, "in_ram", lambda path, mounts=None: True)  # the test's folder stands in
        self.run_dir = tmp_path / "run"  # for $XDG_RUNTIME_DIR; the real one is never touched
        self.run_dir.mkdir(exist_ok=True)
        self.heard_paths = tmp_path / "heard-paths.log"
        monkeypatch.setenv("FAKE_VOICE_SPOKEN", str(self.spoken_file))
        self.asked = tmp_path / "asked.jsonl"  # what each hear request said besides the audio (nothing)
        monkeypatch.setenv("FAKE_VOICE_ASKED", str(self.asked))
        self.cfg = replace(cfg, voice_finish_ms=150)
        self.deps = deps or make_deps(self.cfg, brain or FakeBrain())
        self.deps.player = player
        alive(self.deps.db)
        self.voice = Voice(self.cfg, WORKER)
        self.hf = HandsFree(
            self.cfg, self.voice,
            listener=[sys.executable, str(HERE / "fake_listener.py"),
                      json.dumps({"feed": str(self.feed), "log": str(self.raised), **(listener or {})})],
            play=[sys.executable, str(HERE / "fake_pwplay.py"), json.dumps({"log": str(self.played), **(play or {})})],
            env={**os.environ, "XDG_RUNTIME_DIR": str(self.run_dir)} if env is None else env)
        self.hf.deps = self.deps

    def say(self, text=None, **step):
        with self.feed.open("a") as f:
            f.write(json.dumps({"say": text, **step} if text is not None else step) + "\n")

    def spoken(self):
        return self.spoken_file.read_text().splitlines() if self.spoken_file.exists() else []

    def plays(self):
        """What was played after the chime that says listening has started."""
        return (self.played.read_text().splitlines() if self.played.exists() else [])[2:]

    def turns(self):
        return [dict(row) for row in self.deps.db.execute(
            "SELECT t.question, t.answer, t.route, t.timings, c.title FROM turns t "
            "JOIN conversations c ON c.id = t.conversation_id ORDER BY t.id")]

    async def until(self, done, seconds=10.0):
        end = time.monotonic() + seconds
        while not done():
            assert time.monotonic() < end, f"timed out: {self.hf.status()}, spoken {self.spoken()}"
            await asyncio.sleep(0.02)

    async def quiet(self):
        """Until NOVA has handled what was said and is listening again."""
        await asyncio.sleep(0.3)
        await self.until(lambda: self.hf.phase == "listening" and self.hf._events.empty())

    async def start(self):
        await self.hf.start()
        await self.echo_gone()  # the chime that says listening has started

    async def echo_gone(self):
        """Past the moment after NOVA's speech in which the microphone still hears the speakers."""
        await asyncio.sleep(0.2)

    async def window(self, n=1):
        """Until the tone that opens the reply window after "Go ahead?" has been played and has died away."""
        tone = f"start {len(REPLY_TONE)}"
        await self.until(lambda: self.plays().count(tone) == n and self.plays()[-1] == "end")
        await self.echo_gone()

    async def close(self):
        await self.hf.stop()
        await self.voice.stop()


@pytest.fixture
async def room(corpus_cfg, tmp_path, monkeypatch):
    made = []

    def make(**over):
        made.append(Room(corpus_cfg, tmp_path, monkeypatch, **over))
        return made[-1]

    yield make
    for r in made:
        await r.close()


async def test_off_costs_nothing_and_on_starts_voice_and_one_process(room):
    r = room()
    assert r.hf.status() == {"enabled": False, "state": "off", "detail": "", "phase": "", "heard": "", "error": "",
                             "silent": False, "connections": [], "diag_text": False}
    assert r.hf._proc is None and r.voice.state == "off"
    await r.start()
    assert r.hf.status()["state"] == "listening" and r.voice.state == "ready"  # Hands-free switched Voice on
    proc = r.hf._proc
    await r.hf.start()  # idempotent
    assert r.hf._proc is proc and proc.returncode is None
    await r.hf.stop()
    assert proc.returncode is not None and r.hf._proc is None  # off: the process is gone
    assert r.hf.status()["state"] == "off" and r.voice.state == "ready"  # Voice stays as it is


async def test_speech_without_the_wake_phrase_is_thrown_away(room):
    r = room()
    await r.start()
    r.say(f"the {SECRET} is under the stairs")
    r.say(f"{SECRET} is under the stairs")
    await r.quiet()
    assert r.turns() == [] and r.spoken() == [] and r.plays() == []
    assert r.hf.status()["heard"] == ""
    assert r.deps.db.execute("SELECT count(*) FROM conversations").fetchone()[0] == 0
    await r.close()
    for path in r.cfg.data_dir.rglob("*"):  # nothing about it anywhere in the data folder, logs included
        if path.is_file():
            assert SECRET.encode() not in path.read_bytes(), path
    assert not list((r.cfg.voice_dir / "tmp").iterdir())  # the audio's temp folder is gone too


async def test_a_sentence_after_the_wake_phrase_is_acted_on_and_answered_aloud(room):
    r = room()
    await r.start()
    r.say("Hey NOVA, add buy milk to my todo list.")
    await r.until(lambda: r.plays().count("end") == 1)
    assert backlog_items(r.cfg) == [("buy milk", "Other")]
    (turn,) = r.turns()
    assert turn["question"] == "add buy milk to my todo list." and turn["route"] == "todo"
    assert turn["title"].startswith("Voice 20") and json.loads(turn["timings"])["voice"] == 1
    assert r.spoken() == [f"en: {turn['answer']}"]
    await r.quiet()
    r.say("Hey NOVA, add buy bread to my todo list")
    await r.until(lambda: r.plays().count("end") == 2)
    assert [t["title"] for t in r.turns()] == [turn["title"]] * 2  # one conversation a day
    assert ("buy bread", "Other") in backlog_items(r.cfg)


async def test_more_speech_within_the_finish_window_is_the_same_sentence(room):
    r = room()
    await r.start()
    r.say("Hey NOVA, add buy milk.")  # Whisper closes each piece with a full stop
    await r.until(lambda: r.hf.status()["phase"] == "heard" and r.hf.status()["heard"] == "add buy milk.")
    r.say("to my todo list")
    await r.until(lambda: len(r.turns()) == 1)
    assert r.turns()[0]["question"] == "add buy milk to my todo list"
    await r.quiet()
    r.say("and one more thing")  # after the window: a new utterance, without the wake phrase
    await r.quiet()
    assert len(r.turns()) == 1


TONE = f"start {len(REPLY_TONE)}"


async def test_the_wake_phrase_alone_chimes_and_takes_the_next_utterance(room):
    r = room()
    await r.start()
    r.say("Hey Nova.")
    await r.until(lambda: r.plays().count("end") == 1)
    assert r.plays() == [TONE, "end"] and r.spoken() == []  # a chime, no spoken "Yes?"
    assert not r.raised.exists()  # the listener was not made strict for the chime
    await r.echo_gone()
    r.say("add buy milk to my todo list")  # no wake phrase needed now
    await r.until(lambda: len(r.turns()) == 1)
    assert backlog_items(r.cfg) == [("buy milk", "Other")]


async def stamped(r):
    """Until the listener's last event has come in (nothing reads the events while the chime plays)."""
    while r.hf._events.empty():
        await asyncio.sleep(0.005)


async def test_speech_arriving_just_before_the_chime_ends_is_kept_whole_without_the_chime(room, monkeypatch):
    r = room()
    await r.start()
    play, events, sent = r.hf._play, [], []
    next_, transcribe = r.hf._next, r.hf._transcribe

    async def late(wav):
        await play(wav)
        if wav == REPLY_TONE:  # the chime "ends" 0.03 s after the speech came in
            r.say(speech=True)
            await stamped(r)
            await asyncio.sleep(0.03)

    async def seen(timeout):
        events.append(await next_(timeout))
        return events[-1]

    async def heard(pcm):
        sent.append(pcm)
        return await transcribe(pcm)

    monkeypatch.setattr(r.hf, "_play", late)
    monkeypatch.setattr(r.hf, "_next", seen)
    monkeypatch.setattr(r.hf, "_transcribe", heard)
    r.say("Hey Nova.")
    await r.until(lambda: r.plays().count("end") == 1)
    said = "\0" * 16000 + "what's the time"  # half a second of lead-in (the chime) before the words
    r.say(utterance=said)  # its speech went on after the chime
    await r.until(lambda: len(r.turns()) == 1)
    assert r.turns()[0]["question"] == "what's the time"  # not "the time"
    _, at, pcm, came = next(e for e in events if e[0] == "utterance" and b"the time" in e[2])
    trim = r.hf._tone_end - handsfree.CHIME_EARLY_S
    assert at < r.hf._tone_end and sent[-1] == pcm[len(pcm) - len(sent[-1]):] and len(sent[-1]) < len(pcm)
    assert abs(len(sent[-1]) / 32000 - (came - trim)) < 0.001  # Whisper's audio starts at the trim point


async def test_a_detection_of_the_chime_itself_is_dropped(room, monkeypatch):
    r = room(play={"seconds": 0.12})
    await r.start()
    play = r.hf._play

    async def early(wav):
        if wav == REPLY_TONE:
            r.say(speech=True)  # the microphone hears the chime's start (~40 ms in)
            await stamped(r)
        await play(wav)

    monkeypatch.setattr(r.hf, "_play", early)
    r.say("Hey Nova.")
    await r.until(lambda: r.plays().count("end") == 1)
    r.say(utterance="tell me a joke")
    await r.echo_gone()
    r.say("add buy milk to my todo list")
    await r.until(lambda: len(r.turns()) == 1)
    assert [t["question"] for t in r.turns()] == ["add buy milk to my todo list"]


async def test_the_window_after_the_chime_starts_when_the_chime_ends(room, monkeypatch):
    monkeypatch.setattr(handsfree, "ASK_S", 0.6)
    r = room(play={"seconds": 0.5})
    await r.start()
    r.say("Hey Nova.")
    await r.until(lambda: r.plays().count("end") == 1)
    await asyncio.sleep(0.35)  # past ASK_S from the chime's start, within it from its end
    r.say("add buy milk to my todo list")
    await r.until(lambda: len(r.turns()) == 1)
    assert backlog_items(r.cfg) == [("buy milk", "Other")]


async def test_a_chime_that_cannot_be_played_still_opens_the_window(room):
    r = room(play={"exit": 1})
    await r.start()
    r.say("Hey Nova.")
    await r.until(lambda: "chime could not be played" in r.hf.status()["error"] and TONE in r.plays())
    r.say("add buy milk to my todo list")
    await r.until(lambda: len(r.turns()) == 1)
    assert backlog_items(r.cfg) == [("buy milk", "Other")]


async def test_nothing_after_yes_goes_back_to_listening(room, monkeypatch):
    monkeypatch.setattr(handsfree, "ASK_S", 0.3)
    r = room()
    await r.start()
    r.say("Nova")
    await r.until(lambda: r.plays() == [TONE, "end"])
    await r.quiet()
    r.say("add buy milk to my todo list")  # too late: it needs the wake phrase again
    await r.quiet()
    assert r.turns() == []


async def test_a_read_back_takes_a_yes_without_the_wake_phrase(room):
    r = room()
    await r.start()
    r.say("Hey NOVA, start a run: tidy my downloads")
    await r.window()
    assert r.spoken() == ["en: Start a run: tidy my downloads. Go ahead?"] and runs.list_runs(r.deps.db) == []
    assert r.plays() == ["start 364", "end", f"start {len(REPLY_TONE)}", "end"]  # the tone comes after all of it
    r.say("Yes.")
    await r.until(lambda: len(r.turns()) == 2)
    assert [run.prompt for run in runs.list_runs(r.deps.db)] == ["tidy my downloads"]
    assert r.turns()[1]["question"] == "yes" and r.turns()[1]["answer"].startswith("Started run")


async def test_silence_after_a_read_back_leaves_it(room, monkeypatch):
    monkeypatch.setattr(handsfree, "REPLY_S", 0.3)
    r = room()
    await r.start()
    r.say("Hey NOVA, start a run: tidy my downloads")
    await r.until(lambda: len(r.spoken()) == 2)
    assert r.spoken()[1] == "en: Leaving that." and runs.list_runs(r.deps.db) == []
    assert r.deps.pending == {}  # really dropped: a later yes, typed or spoken, finds nothing
    await r.quiet()
    status = r.hf.status()
    assert status["state"] == "listening" and status["error"] == "" and status["detail"] == ""  # nothing went wrong
    left = r.turns()[1]  # the page shows how the window ended, in NOVA's own words
    assert (left["question"], left["answer"], left["route"]) == ("(no clear answer)", "Leaving that.", "left")
    assert json.loads(left["timings"]) == {"voice": 1}
    r.say("yes")  # without the wake phrase, after the window: not for NOVA
    await r.quiet()
    assert runs.list_runs(r.deps.db) == [] and len(r.turns()) == 2


@pytest.mark.parametrize("loose", ["ok", "sure, go ahead", "go", "dobrze", "stop", f"the {SECRET} is a yes"])
async def test_anything_but_a_clear_reply_leaves_it_and_is_not_kept(room, loose):
    r = room()
    await r.start()
    r.say("Hey NOVA, start a run: tidy my downloads")
    await r.window()
    seen = []
    r.say(loose)
    while len(r.spoken()) < 2:
        seen.append(r.hf.status()["heard"])
        await asyncio.sleep(0.01)
    assert r.spoken()[1] == "en: Leaving that." and r.deps.pending == {} and runs.list_runs(r.deps.db) == []
    assert set(seen) == {"start a run: tidy my downloads"}  # the words were never shown
    # nor sent to a turn or stored: only that no clear answer came
    assert [t["question"] for t in r.turns()] == ["start a run: tidy my downloads", "(no clear answer)"]
    assert r.hf.status()["error"] == ""
    await r.quiet()
    r.say("yes")  # the window is closed
    await r.quiet()
    assert runs.list_runs(r.deps.db) == []


async def test_a_clear_no_cancels_through_the_turn(room):
    r = room()
    await r.start()
    r.say("Hey NOVA, start a run: tidy my downloads")
    await r.window()
    r.say("Hey Nova, no.")  # a wake phrase said anyway is not part of the reply
    await r.until(lambda: len(r.turns()) == 2)
    assert r.turns()[1]["question"] == "no" and r.turns()[1]["answer"] == "Cancelled. Nothing was done."
    assert runs.list_runs(r.deps.db) == []


# security-sensitive devices: not by voice, unless the owner set [voice] sensitive_by_voice

async def test_a_sensitive_device_is_refused_by_voice_and_nothing_waits(room, corpus_cfg):
    deps, ha = home_deps(corpus_cfg, "open the garage", "garage", "open")
    r = room(deps=deps)
    await r.start()
    r.say("Hey NOVA, open the garage")
    await r.until(lambda: r.plays().count("end") == 1)
    assert r.spoken() == [f"en: {commands.BY_VOICE_REFUSED}"]
    assert r.deps.pending == {} and ha.calls == []
    await r.echo_gone()
    r.say("yes")
    await r.quiet()
    assert ha.calls == [] and len(r.turns()) == 1


async def test_a_sensitive_device_by_voice_when_the_setting_allows_it(room, corpus_cfg):
    deps, ha = home_deps(corpus_cfg, "open the garage", "garage", "open")
    r = room(deps=replace(deps, cfg=replace(corpus_cfg, voice_sensitive_by_voice=True)))
    await r.start()
    r.say("Hey NOVA, open the garage")
    await r.window()
    assert r.spoken() == ["en: Open Garage (cover.garage).", "en: This is security-sensitive. Say yes to confirm."]
    r.say("Yes.")
    await r.until(lambda: len(r.turns()) == 2)
    assert ha.calls == [("cover.open_cover", {"entity_id": "cover.garage"})]


async def test_an_ordinary_device_is_still_read_back_by_voice(room, corpus_cfg):
    deps, ha = home_deps(corpus_cfg, "turn off the kitchen light", "kitchen light", "off")
    r = room(deps=deps)
    await r.start()
    r.say("Hey NOVA, turn off the kitchen light")
    await r.window()
    assert r.spoken() == ["en: Turn off Kitchen light (light.kitchen). Go ahead?"]
    r.say("yes")
    await r.until(lambda: len(r.turns()) == 2)
    assert ha.calls == [("light.turn_off", {"entity_id": "light.kitchen"})]


async def test_stop_ends_the_speech_at_once(room):
    answer = ["The first sentence is a rather long one. ", "The second sentence is never heard. ", "Nor is the third one."]
    r = room(brain=FakeBrain(answer), play={"seconds": 1.0})
    await r.start()
    r.say("Hey NOVA, tell me about the voice latency")
    await r.until(lambda: r.hf.status()["phase"] == "speaking" and r.plays() == ["start 364"])
    assert json.loads(r.raised.read_text().splitlines()[-1]) == {"mode": "raised"}  # speech must be louder now
    r.say("add buy milk to my todo list")  # anything but a stop word is not acted on while NOVA speaks
    await asyncio.sleep(0.2)
    assert r.hf.status()["phase"] == "speaking"
    started = time.monotonic()
    r.say("Stop.")
    await r.until(lambda: r.hf.status()["phase"] == "listening")
    assert time.monotonic() - started < 0.6
    await asyncio.sleep(1.2)
    assert r.plays() == ["start 364"]  # killed mid-sentence; the queued sentences were dropped
    assert len(r.turns()) == 1 and backlog_items(r.cfg) == []  # the turn itself stays recorded
    assert json.loads(r.raised.read_text().splitlines()[-1]) == {"mode": "normal"}


async def test_stop_interrupts_even_when_the_reply_has_the_word_in_it(room):
    r = room(brain=FakeBrain(["To end the speech at any time, say stop. ", "This sentence is never heard at all."]),
             play={"seconds": 1.0})
    await r.start()
    r.say("Hey NOVA, tell me about the voice latency")
    await r.until(lambda: r.plays() == ["start 364"])
    r.say("Stop.")
    await r.until(lambda: r.hf.status()["phase"] == "listening")
    await asyncio.sleep(1.2)
    assert r.plays() == ["start 364"]


async def test_novas_own_sentence_heard_back_does_not_interrupt_it(room):
    r = room(brain=FakeBrain(["Stop."]), play={"seconds": 0.5})
    await r.start()
    r.say("Hey NOVA, tell me about the voice latency")
    await r.until(lambda: r.plays() == ["start 364"])
    r.say("Stop.")  # the microphone hearing the speakers say the very sentence that is playing
    await r.until(lambda: r.hf.status()["phase"] == "listening")
    assert r.plays() == ["start 364", "end"]  # played to its end


async def test_what_started_while_nova_spoke_is_not_a_reply(room):
    r = room(play={"seconds": 0.4})
    await r.start()
    r.say("Hey NOVA, start a run: tidy my downloads")
    await r.until(lambda: r.plays() == ["start 364"])
    r.say(speech=True)  # the microphone hears "… Go ahead?" from the speakers
    await r.until(lambda: r.plays().count("end") == 1)
    r.say("yes go ahead")  # … and that utterance ends after NOVA stopped speaking
    await asyncio.sleep(0.5)
    assert runs.list_runs(r.deps.db) == [] and len(r.turns()) == 1


class Music:
    """A stand-in player that is playing at volume 70. `pausable=False`: it refuses to pause."""

    def __init__(self, pausable=True):
        self.volume, self.title, self.state, self.pausable, self.did = 70, "A song", "playing", pausable, []

    async def status(self):
        return {"state": self.state}

    async def play(self, words, video=False):
        self.did.append("play")
        self.state = "playing"
        return Did(f"Playing: {words}.", changed=True)

    async def control(self, action, value=None):
        self.did.append(action if value is None else (action, value))
        if action == "stop":
            self.state = "idle"
            return Did("Stopped.", changed=True)
        if action == "next":
            self.state = "playing"
            return Did("Playing: The next song.", changed=True)
        if action == "pause" and not self.pausable:
            return Did("Could not do that: no answer.", "error")
        if action in ("pause", "resume"):
            self.state = "paused" if action == "pause" else "playing"
            return Did("Paused." if action == "pause" else "Playing: A song.", changed=True)
        self.volume = value
        return Did(f"Volume {value}.", changed=True)


async def test_music_is_paused_from_the_wake_phrase_until_the_turn_is_over(room):
    music = Music()
    r = room(player=music, play={"seconds": 0.3})
    await r.start()
    await r.until(lambda: r.raised.exists())
    assert json.loads(r.raised.read_text().splitlines()[-1]) == {"mode": "music"}  # music plays
    r.say(f"the {SECRET} song is nice")
    await r.quiet()
    assert music.did == []  # no wake phrase, no change
    await ask_over_music(r, "start a run: tidy my downloads")  # over music: not with the wake phrase
    await r.window(2)  # the chime after the wake phrase, then the reply tone
    assert music.state == "paused" and r.hf.phase == "listening"  # quiet through the whole "Go ahead?" window
    r.say("yes")
    await r.until(lambda: len(r.turns()) == 2)
    await r.quiet()
    assert music.did == ["pause", "resume"] and music.state == "playing" and music.volume == 70


async def test_music_comes_back_after_yes_with_no_sentence_and_after_a_reply_that_fails(room, monkeypatch):
    monkeypatch.setattr(handsfree, "ASK_S", 0.3)
    music = Music()
    r = room(player=music, play={"exit": 1})
    await r.start()
    r.say("Hey NOVA")  # over music a bare "NOVA" wakes only before a fixed-phrase command
    await r.until(lambda: music.state == "paused")
    await r.until(lambda: music.did == ["pause", "resume"])  # nothing came after the chime
    await r.quiet()
    await ask_over_music(r, "add buy milk to my todo list")
    await r.until(lambda: len(r.turns()) == 1)
    await r.quiet()
    assert music.did == ["pause", "resume"] * 2 and music.state == "playing"


async def test_music_comes_back_when_hands_free_is_switched_off_mid_turn(room):
    music = Music()
    r = room(player=music, play={"seconds": 1})
    await r.start()
    r.say("Hey NOVA, add buy milk to my todo list")
    await r.until(lambda: TONE in r.plays())  # over music: the chime that asks for the sentence
    await r.hf.stop()  # even in the instant the sound is being started
    assert music.did == ["pause", "resume"] and music.state == "playing"
    await asyncio.sleep(1.2)
    assert "end" not in r.plays()  # nothing goes on playing with nobody holding it


async def test_a_pause_the_owner_asked_for_stays(room):
    music = Music()
    r = room(player=music)
    await r.start()
    r.say("Hey NOVA, pause the music")
    await r.until(lambda: len(r.turns()) == 1)
    await r.quiet()
    assert music.state == "paused" and "resume" not in music.did


async def test_a_player_that_cannot_be_paused_is_turned_down_and_back(room):
    music = Music(pausable=False)
    r = room(player=music)
    await r.start()
    await ask_over_music(r, "add buy milk to my todo list")
    await r.until(lambda: len(r.turns()) == 1)
    await r.quiet()
    assert music.did == ["pause", ("volume", 14), ("volume", 70)] and music.volume == 70


def modes(r):
    return [json.loads(line)["mode"] for line in r.raised.read_text().splitlines()]


async def test_over_music_a_wake_phrase_behind_lyrics_is_heard_and_the_command_carried_out(room):
    music = Music()
    r = room(player=music)
    await r.start()
    r.say(f"the {SECRET} night goes on and on hey NOVA, stop the music")
    await r.until(lambda: len(r.turns()) == 1)
    await r.quiet()
    assert music.did == ["pause", "stop"] and music.state == "idle"
    assert r.turns()[0]["question"] == "stop the music"  # the lyrics before the phrase are gone
    assert modes(r) == ["music", "normal", "raised", "normal"]  # paused: quiet room; NOVA speaks; idle
    assert SECRET not in json.dumps(r.turns()) + json.dumps(r.hf.status())


async def test_over_music_a_bare_nova_before_a_player_command_wakes(room):
    music = Music()
    r = room(player=music)
    await r.start()
    r.say(f"{SECRET} {SECRET} under the lights, Nova, next")
    await r.until(lambda: len(r.turns()) == 1)
    await r.quiet()
    assert r.turns()[0]["question"] == "next" and "next" in music.did and music.state == "playing"


@pytest.mark.parametrize("said", [f"shine like a nova over {SECRET} bay", f"supernova {SECRET} tonight",
                                  f"the nova, the {SECRET} of the night"])
async def test_lyrics_that_merely_have_nova_in_them_do_nothing(room, said):
    music = Music()
    r = room(player=music)
    await r.start()
    r.say(said)
    await r.quiet()
    assert music.did == [] and r.turns() == [] and r.spoken() == [] and r.hf.status()["heard"] == ""


async def test_over_music_a_cut_wake_phrase_asks_and_the_next_utterance_is_the_sentence(room):
    music = Music()
    r = room(player=music)
    await r.start()
    r.say(f"{SECRET} all night long hey NOVA")
    r.say("add buy")  # the next piece, started at the cut: it is not the sentence
    await r.until(lambda: r.plays().count("end") == 1)
    assert r.plays() == [TONE, "end"] and r.spoken() == [] and music.state == "paused"
    await r.echo_gone()
    r.say("add buy milk to my todo list")
    await r.until(lambda: len(r.turns()) == 1)
    await r.quiet()
    assert backlog_items(r.cfg) == [("buy milk", "Other")]
    assert music.did == ["pause", "resume"] and music.state == "playing"  # back after the turn


def nowhere(r, brain, word=SECRET):
    """`word` reached no turn, no state and no model."""
    return word not in json.dumps(r.turns()) + json.dumps(r.hf.status()) + repr(brain.calls)


async def test_over_music_a_fixed_command_is_carried_out_and_the_next_piece_is_not_appended(room):
    music, brain = Music(), FakeBrain()
    r = room(player=music, brain=brain)
    await r.start()
    r.say(f"the {SECRET} night goes on hey NOVA, next")
    r.say(f"and the {SECRET} keeps on singing")  # the next piece, recorded while the song still played
    await r.until(lambda: len(r.turns()) == 1)
    await r.quiet()
    assert [t["question"] for t in r.turns()] == ["next"] and "next" in music.did and nowhere(r, brain)


async def test_over_music_anything_but_a_fixed_command_asks_yes_and_drops_what_was_recorded_before(room):
    music, brain = Music(), FakeBrain()
    r = room(player=music, brain=brain)
    await r.start()
    r.say(f"{SECRET} all night hey NOVA tell me a joke")
    r.say(f"the {SECRET} chorus")  # began before the pause: lyrics
    await r.until(lambda: r.plays().count("end") == 1)
    assert r.plays() == [TONE, "end"] and r.spoken() == []
    await r.echo_gone()
    r.say("add buy milk to my todo list")  # in the quiet room
    await r.until(lambda: len(r.turns()) == 1)
    await r.quiet()
    assert [t["question"] for t in r.turns()] == ["add buy milk to my todo list"] and nowhere(r, brain)
    assert "joke" not in json.dumps(r.turns()) + repr(brain.calls)
    assert music.did == ["pause", "resume"]
    assert modes(r) == ["music", "normal", "raised", "normal", "music"]  # quiet from the pause; no bar for the chime


@pytest.mark.parametrize("state,pausable", [("playing", False), ("loading", True)])
async def test_while_the_music_still_sounds_the_listener_stays_strict_for_the_whole_turn(room, monkeypatch, state,
                                                                                        pausable):
    monkeypatch.setattr(handsfree, "REPLY_S", 0.6)
    music = Music(pausable=pausable)
    music.state = state
    r = room(player=music)
    await r.start()
    r.say(f"{SECRET} hey NOVA")
    await r.until(lambda: r.plays().count("end") == 1)
    await r.echo_gone()
    r.say("start a run: tidy my downloads")  # the owner, louder than the music
    await r.window(2)
    r.say("yes", quiet=True)  # a lyric "yes" at the music's level: under the raised bar
    await r.until(lambda: r.spoken()[-1:] == ["en: Leaving that."])
    await r.quiet()
    assert runs.list_runs(r.deps.db) == [] and modes(r) == ["music", "raised", "music"]


LYRIC = "baby"  # sung after the owner's words, in the same piece


@pytest.mark.parametrize("said", [f"hey NOVA remember the key is under the mat oh {LYRIC} {LYRIC}",
                                  f"hey NOVA find me something to cook for dinner tonight oh {LYRIC}",
                                  f"hey NOVA add buy milk to my todo list oh {LYRIC}",
                                  "hey NOVA play some music la la la", f"hey NOVA next {LYRIC} {LYRIC}"])
async def test_over_music_only_a_player_control_without_free_text_comes_with_the_wake_phrase(room, corpus_cfg, said):
    kept, brain, jev = [], FakeBrain(), FakeJev(None)

    async def remember(text):
        kept.append(text)
        return {"id": "abc12345-1", "node": {"id": "fact:abc12345-1", "kind": "fact", "grp": "memory",
                                             "title": text, "excerpt": text, "path": None}}

    deps = make_deps(corpus_cfg, brain, remember=remember)
    deps.jev = jev
    music = Music()
    r = room(deps=deps, player=music)
    await r.start()
    r.say(f"{SECRET} {said}")
    await r.until(lambda: r.plays().count("end") == 1)
    await r.quiet()
    assert r.plays() == [TONE, "end"] and r.spoken() == [] and r.turns() == [] and kept == [] and music.did == ["pause", "resume"]
    for word in (SECRET, LYRIC, "la la"):
        assert word not in json.dumps(r.hf.status()) + repr(brain.calls) + repr(jev.calls)


async def test_over_music_a_volume_comes_with_the_wake_phrase(room):
    music = Music()
    r = room(player=music)
    await r.start()
    r.say(f"{SECRET} hey NOVA volume 30")
    await r.until(lambda: len(r.turns()) == 1)
    await r.quiet()
    assert r.turns()[0]["question"] == "volume 30" and music.volume == 30


async def test_playback_started_elsewhere_during_the_turn_keeps_the_listener_strict(room, monkeypatch):
    monkeypatch.setattr(handsfree, "ASK_S", 0.5)
    music = Music()
    r = room(player=music)
    await r.start()
    r.say(f"{SECRET} hey NOVA")
    await r.until(lambda: music.state == "paused")
    music.state = "playing"  # the owner pressed play on the page
    await r.until(lambda: r.plays().count("end") == 1)
    await r.echo_gone()
    r.say(f"{SECRET} lyrics", quiet=True)
    await r.until(lambda: r.hf.status()["heard"] == "" and r.hf.phase == "listening" and modes(r)[-1] == "music")
    assert r.turns() == [] and modes(r) == ["music", "normal", "raised", "music"]


@pytest.mark.parametrize("said,lyric", [(f"{SECRET} hey NOVA", "Stop."), (f"{SECRET} hey NOVA, next", "Wait.")])
async def test_a_stop_word_sung_before_the_pause_does_not_cut_nova(room, said, lyric):
    music = Music()
    r = room(player=music, play={"seconds": 0.3})
    await r.start()
    r.say(said)
    r.say(lyric)  # still queued from before the pause
    await r.until(lambda: r.plays().count("end") == 1)  # the chime, or the answer
    assert r.plays() == ([TONE] if said.endswith("hey NOVA") else ["start 364"]) + ["end"]  # played to its end
    if said.endswith("next"):
        await r.until(lambda: len(r.turns()) == 1)
        assert r.turns()[0]["question"] == "next"


async def test_an_instrumental_piece_is_transcribed_once(room):
    music = Music()
    r = room(player=music)
    await r.start()
    r.say("noise:")  # Whisper found no speech at all
    await r.quiet()
    assert r.asked.read_text().splitlines() == [json.dumps([])] and music.did == []


@pytest.mark.parametrize("said,question", [
    (f"Yakışırız {SECRET} cehenni hey NOVA, stop the music", "stop the music"),  # foreign lyrics, then the owner
    (f"noise:{SECRET} {SECRET} hey NOVA, stop the music", "stop the music"),  # the music's figures, a fixed command
])
async def test_a_piece_the_filters_would_drop_still_wakes_and_a_fixed_command_is_carried_out(room, said, question):
    music = Music()
    r = room(player=music)
    await r.start()
    r.say(said)
    await r.until(lambda: len(r.turns()) == 1)
    await r.quiet()
    assert r.turns()[0]["question"] == question and music.did == ["pause", "stop"]
    asked = [json.loads(line) for line in r.asked.read_text().splitlines()]
    assert asked == [[]]  # once, told nothing: the worker always hears English


@pytest.mark.parametrize("said", [f"Yakışırız {SECRET} hey NOVA, tell me a joke",
                                  f"mumble:{SECRET} hey NOVA tell me a joke"])
async def test_a_piece_the_filters_would_drop_wakes_but_only_asks_yes_for_anything_else(room, said):
    music = Music()
    r = room(player=music)
    await r.start()
    r.say(said)
    await r.until(lambda: r.plays() == [TONE, "end"])
    await r.quiet()
    assert r.turns() == [] and r.spoken() == [] and music.did == ["pause", "resume"]


async def test_with_the_player_idle_the_wake_phrase_must_still_start_the_utterance(room):
    music = Music()
    music.state = "idle"
    r = room(player=music)
    await r.start()
    r.say("blah hey NOVA, add buy milk to my todo list")
    await r.quiet()
    assert r.turns() == [] and r.spoken() == [] and backlog_items(r.cfg) == []
    assert not r.raised.exists() or "music" not in modes(r)


async def test_a_stream_of_pieces_keeps_at_most_three_waiting(room):
    music = Music()
    r = room(player=music)
    await r.start()
    for i in range(10):
        r.say(f"slow:{SECRET} verse {i}")  # Whisper slower than the pieces come
    deepest = 0
    end = time.monotonic() + 3
    while time.monotonic() < end:
        deepest = max(deepest, sum(e[0] == "utterance" for e in r.hf._events._items))
        await asyncio.sleep(0.01)
    asked = r.asked.read_text().splitlines()
    assert deepest <= 3 and len(asked) < 10  # the oldest were dropped unheard
    assert r.turns() == [] and r.spoken() == [] and music.did == []


async def test_a_reply_that_cannot_be_spoken_is_still_recorded_and_shown(room):
    r = room(play={"exit": 1})
    await r.start()
    r.say("Hey NOVA, add buy milk to my todo list")
    await r.until(lambda: "could not be spoken" in r.hf.status()["error"])
    assert r.hf.status()["state"] == "listening"
    assert len(r.turns()) == 1 and backlog_items(r.cfg) == [("buy milk", "Other")]
    await r.echo_gone()
    r.say("Hey NOVA, add call mum to my todo list")  # and it keeps listening
    await r.until(lambda: len(r.turns()) == 2)


async def test_a_meal_request_is_read_back_and_a_yes_starts_the_run_the_start_button_would(room):
    r = room()
    await r.start()
    r.say("Hey NOVA, find me something to cook for dinner tonight.")
    await r.window()
    assert r.spoken() == ["en: Start a run to find meals: find me something to cook for dinner tonight. Go ahead?"]
    assert runs.list_runs(r.deps.db) == [] and r.turns()[0]["route"] == "confirm-run"
    r.say("Yeah.")
    await r.until(lambda: len(r.turns()) == 2)
    (run,) = runs.list_runs(r.deps.db)
    assert (run.prompt, run.skill) == ("find me something to cook for dinner tonight.", "kitchen-meals")
    assert r.turns()[1]["question"] == "yes" and r.turns()[1]["answer"].startswith(f"Started run {run.id}")
    await r.until(lambda: r.spoken()[-1].startswith(f"en: Started run {run.id}"))
    # the page's Start button on the same sentence queues the same run
    typed = make_deps(r.cfg, FakeBrain())
    alive(typed.db)
    async for _ in run_turn(typed, None, "find me something to cook for dinner tonight.", run=True, skill="kitchen-meals"):
        pass
    assert [(x.prompt, x.skill) for x in runs.list_runs(typed.db)] == [(run.prompt, run.skill)] * 2


async def test_a_meal_request_by_voice_is_left_without_a_clear_yes(room, monkeypatch):
    monkeypatch.setattr(handsfree, "REPLY_S", 0.3)
    r = room()
    await r.start()
    r.say("Hey NOVA, what should I cook tonight")
    await r.window()
    r.say("no")
    await r.until(lambda: len(r.turns()) == 2)
    assert r.turns()[1]["answer"] == "Cancelled. Nothing was done."
    await r.quiet()
    r.say("Hey NOVA, what should I cook tonight")
    await r.until(lambda: r.spoken()[-1] == "en: Leaving that.")
    assert runs.list_runs(r.deps.db) == [] and r.deps.pending == {}


async def test_a_meal_request_with_no_runner_says_it_was_not_started(room):
    r = room()
    await r.start()
    r.deps.db.execute("DELETE FROM runner_heartbeat")
    r.deps.db.commit()
    r.say("Hey NOVA, what should I cook tonight")
    await r.window()
    r.say("yes.")
    await r.until(lambda: len(r.turns()) == 2)
    assert r.turns()[1]["answer"].startswith("Not started: ") and runs.list_runs(r.deps.db) == []


# -- noise is not a sentence ---------------------------------------------------------------

@pytest.mark.parametrize("answer,dropped", [
    ({"language": "en", "no_speech_prob": 0.02, "avg_logprob": -0.3}, False),
    ({"language": "en", "no_speech_prob": 0.6, "avg_logprob": -1.0}, False),
    ({"language": "en", "no_speech_prob": None, "avg_logprob": None}, True),  # no figures: nothing supports it
    ({"language": "en"}, True),
    ({"language": "en", "no_speech_prob": 0.61, "avg_logprob": -0.3}, True),
    ({"language": "en", "no_speech_prob": 0.02, "avg_logprob": -1.01}, True),
])
def test_whispers_own_doubt_is_noise(answer, dropped):
    assert noise(answer) is dropped


@pytest.mark.parametrize("said", [
    "noise:Hey NOVA, add buy milk to my todo list",
    "mumble:Hey NOVA, add buy milk to my todo list",
])
async def test_noise_with_the_wake_phrase_in_it_is_thrown_away(room, said):
    r = room()
    await r.start()
    r.say(said)
    await r.quiet()
    assert r.turns() == [] and r.spoken() == [] and backlog_items(r.cfg) == [] and r.hf.status()["heard"] == ""




async def test_the_worker_is_never_told_a_language_and_hears_english(room, tmp_path):
    r = room()
    await r.voice.start()
    heard = await r.voice.hear(handsfree._wav(b"Hey Nova"), ".wav", "wav", figures=True, base=tmp_path)
    assert (heard["text"], heard["language"]) == ("Hey Nova", "en") and "ours" not in heard
    assert [json.loads(line) for line in r.asked.read_text().splitlines()] == [[]]


async def test_the_wake_phrase_alone_counts_however_unsure_whisper_was_of_one_word(room):
    r = room()
    await r.start()
    r.say("mumble:Nova.")
    await r.until(lambda: r.plays() == [TONE, "end"])


@pytest.mark.parametrize("junk", ["noise:thank you for watching this video",
                                  "mumble:Thank you."])
async def test_noise_after_yes_is_ignored_and_the_window_stays_open(room, junk):
    r = room()
    await r.start()
    r.say("Nova")
    await r.until(lambda: r.plays().count("end") == 1)
    await r.echo_gone()
    r.say(junk)
    await asyncio.sleep(0.5)
    assert r.turns() == [] and r.spoken() == [] and r.hf.status()["heard"] == ""
    r.say("add buy milk to my todo list")  # still inside the window
    await r.until(lambda: len(r.turns()) == 1)
    assert backlog_items(r.cfg) == [("buy milk", "Other")]


async def test_a_short_question_after_yes_is_taken(room):
    r = room()
    await r.start()
    r.say("Nova")
    await r.until(lambda: r.plays().count("end") == 1)
    await r.echo_gone()
    r.say("What time is it?")
    await r.until(lambda: len(r.turns()) == 1)
    assert r.turns()[0]["question"] == "What time is it?"


async def test_noise_does_not_continue_a_sentence(room):
    r = room()
    await r.start()
    r.say("Hey NOVA, add buy milk to my todo list.")
    r.say("noise:Yakışırız cehenni.")
    await r.until(lambda: len(r.turns()) == 1)
    assert r.turns()[0]["question"] == "add buy milk to my todo list."


async def test_the_sentence_and_the_reply_are_both_heard_as_english(room):
    r = room()
    await r.start()
    r.say("Hey NOVA, start a run: tidy my downloads")
    await r.window()
    r.say("Yes.")
    await r.until(lambda: len(r.turns()) == 2)
    asked = [json.loads(line) for line in r.asked.read_text().splitlines()]
    assert asked == [[], []]  # neither is told a language: the worker always hears English
    assert len(runs.list_runs(r.deps.db)) == 1


@pytest.mark.parametrize("doubtful", ["noise:yes", "mumble:Yeah."])
async def test_a_yes_whisper_doubts_is_not_a_yes(room, monkeypatch, doubtful):
    monkeypatch.setattr(handsfree, "REPLY_S", 0.6)
    r = room()
    await r.start()
    r.say("Hey NOVA, start a run: tidy my downloads")
    await r.window()
    r.say(doubtful)  # a cough or the TV, written as a yes
    await r.until(lambda: r.spoken()[-1] == "en: Leaving that.")
    assert runs.list_runs(r.deps.db) == [] and r.deps.pending == {}
    assert [t["question"] for t in r.turns()] == ["start a run: tidy my downloads", "(no clear answer)"]


async def test_a_confident_yes_is_carried_out(room):
    r = room()
    await r.start()
    r.say("Hey NOVA, start a run: tidy my downloads")
    await r.window()
    r.say("Yeah.")
    await r.until(lambda: len(r.turns()) == 2)
    assert len(runs.list_runs(r.deps.db)) == 1


@pytest.mark.parametrize("unsure", ["mumble:No.", "noise:no"])
async def test_a_no_whisper_doubts_still_cancels(room, unsure):
    r = room()
    await r.start()
    r.say("Hey NOVA, start a run: tidy my downloads")
    await r.window()
    r.say(unsure)  # a false no only cancels
    await r.until(lambda: len(r.turns()) == 2)
    assert r.turns()[1]["answer"] == "Cancelled. Nothing was done." and runs.list_runs(r.deps.db) == []


async def test_noise_in_the_reply_window_is_not_an_answer_but_a_clear_yes_is(room):
    r = room()
    await r.start()
    r.say("Hey NOVA, start a run: tidy my downloads")
    await r.window()
    r.say("noise:you")
    await r.quiet()
    assert r.deps.pending != {} and len(r.spoken()) == 1  # the window is still open
    r.say("Yes.")
    await r.until(lambda: len(r.turns()) == 2)
    assert [run.prompt for run in runs.list_runs(r.deps.db)] == ["tidy my downloads"]


async def test_a_listening_process_that_stops_is_started_again(room):
    r = room()
    await r.start()
    proc = r.hf._proc
    r.say(end=True)  # the recorder ended on its own
    await r.until(lambda: r.hf.status()["state"] == "error")
    status = r.hf.status()
    assert "microphone" in status["detail"] and "retrying in" in status["detail"] and status["enabled"] is True
    assert proc.returncode is not None
    r.feed.write_text("")  # the microphone is back
    await r.until(lambda: r.hf.status()["state"] == "listening" and r.hf._proc is not None)
    await r.echo_gone()
    r.say("Hey NOVA, add buy milk to my todo list")
    await r.until(lambda: len(r.turns()) == 1)
    await r.hf.stop()
    assert r.hf.status()["enabled"] is False and r.hf._proc is None


async def test_a_listening_process_that_cannot_start_is_an_error_that_retries(room):
    r = room(listener={"fail": True})
    await r.hf.start()
    status = r.hf.status()
    assert status["state"] == "error" and "no microphone here; retrying in" in status["detail"]
    await r.hf.stop()  # also while it waits to try again
    assert r.hf.status()["state"] == "off"


async def test_one_failed_transcription_is_skipped(room):
    r = room()
    await r.start()
    r.say("fail-this")
    r.say("Hey NOVA, add buy milk to my todo list")
    await r.until(lambda: len(r.turns()) == 1)
    assert r.hf.status()["state"] == "listening" and r.hf.status()["detail"] == ""


async def test_a_voice_worker_that_is_gone_is_started_again(room):
    r = room()
    await r.start()
    await r.voice.stop()
    r.say("Hey NOVA, add buy milk to my todo list")
    await r.until(lambda: "voice stopped" in r.hf.status()["detail"])
    await r.until(lambda: r.hf.status()["state"] == "listening" and r.voice.state == "ready")


# the audio of an utterance never touches a disk

def files(folder):
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())


async def test_utterance_audio_passes_through_memory_only(room):
    r = room()
    left = r.run_dir / f"nova-{r.cfg.port}" / "hear" / "tmpcrash" / "in.wav"
    left.parent.mkdir(parents=True)
    left.write_bytes(b"what a crashed NOVA left behind")
    await r.start()
    assert not left.exists()  # swept when Hands-free starts
    hear = r.run_dir / f"nova-{r.cfg.port}" / "hear"
    assert hear.stat().st_mode & 0o777 == 0o700 and hear.parent.stat().st_mode & 0o777 == 0o700
    before = files(r.cfg.data_dir)
    r.say(f"the {SECRET} is under the stairs")
    r.say("Hey NOVA, add buy milk to my todo list")
    await r.until(lambda: len(r.turns()) == 1)
    await r.quiet()
    paths = r.heard_paths.read_text().splitlines()
    assert len(paths) == 2 and all(p.startswith(str(hear) + "/") for p in paths)  # where Whisper read them
    assert not any(str(r.cfg.data_dir) in p for p in paths)
    assert not list(hear.iterdir())  # and each was deleted at once
    assert [f for f in files(r.cfg.data_dir) if f not in before and not f.startswith("nova.db")] == []
    await r.hf.stop()
    assert not hear.exists()


async def test_hands_free_refuses_to_start_without_a_folder_in_memory(room, monkeypatch):
    r = room(env={"PATH": os.environ["PATH"]})  # no XDG_RUNTIME_DIR
    await r.hf.start()
    status = r.hf.status()
    assert status["state"] == "error" and "XDG_RUNTIME_DIR" in status["detail"] and status["enabled"] is False
    assert "retrying" not in status["detail"] and r.hf._proc is None
    assert r.voice.state == "ready"  # nothing records, but the page's mic button and spoken answers still work
    on_disk = room()
    monkeypatch.setattr(handsfree, "in_ram", lambda path, mounts=None: False)
    await on_disk.hf.start()
    status = on_disk.hf.status()
    assert status["state"] == "error" and "is on a disk" in status["detail"] and on_disk.hf._proc is None


async def test_the_listener_gets_the_silence_and_the_sensitivity(room, tmp_path):
    r = room(listener={"argv": str(tmp_path / "argv.json")})
    await r.hf.start()
    assert json.loads((tmp_path / "argv.json").read_text()) == [str(r.cfg.voice_silence_ms), "0.3"]


def test_a_sensitivity_outside_0_and_1_stops_the_listener_before_it_records():
    proc = subprocess.run([sys.executable, "-m", "nova.listenworker", "700", "1.5", "--", "false"],
                          capture_output=True, timeout=30)
    answer = json.loads(proc.stdout.splitlines()[0])
    assert proc.returncode == 1 and answer["ready"] is False and "sensitivity" in answer["error"]
    low = subprocess.run([sys.executable, "-m", "nova.listenworker", "700", "0.1", "--", "false"],
                         capture_output=True, timeout=30)  # 0.1 - STAY < 0: silence would never end an utterance
    assert json.loads(low.stdout.splitlines()[0])["ready"] is False


def test_the_ignored_report_shows_the_bar_in_force():
    import numpy

    from nova.listenworker import MODES, Ignored
    loud = numpy.full(FRAME, 0.01, numpy.float32)
    db = 10 * math.log10(0.01 ** 2)
    found, modes = Ignored(), {**MODES, "normal": (0.45, -60.0)}
    got = [found.feed(loud, db, 0.4, False, "normal", modes) for _ in range(10)]
    got.append(found.feed(loud, -80.0, 0.4, False, "normal", modes))
    assert [g["bar"] for g in got if g] == [{"chance": 0.45, "level": -60.0}]


async def test_the_chime_says_that_listening_started(room):
    r = room()
    await r.hf.start()
    assert r.played.read_text().splitlines() == [f"start {len(CHIME)}", "end"]


async def test_the_listener_log_starts_afresh(room):
    r = room()
    r.cfg.voice_dir.mkdir(parents=True)
    (r.cfg.voice_dir / "listener.log").write_text("old lines\n" * 1000)
    await r.hf.start()
    assert "old lines" not in (r.cfg.voice_dir / "listener.log").read_text()


async def test_the_check_feeds_a_clip_in_place_of_the_microphone(room):
    r = room()
    with pytest.raises(Exception) as off:
        await r.hf.check()
    assert off.value.status == 409  # only while Hands-free is on
    await r.start()
    assert await r.hf.check() == {"wake": True, "sentence": "what time is it?", "heard": "Hey NOVA, what time is it?"}
    assert r.hf.status()["state"] == "listening" and r.turns() == []  # no turn
    assert not list((r.cfg.voice_dir / "tmp").iterdir())
    await r.close()
    deaf = room(listener={"clip": "They know what time it is."})
    await deaf.start()
    assert (await deaf.hf.check())["wake"] is False


def test_hands_free_check():
    listening = {"state": "listening"}
    assert hands_free_check({"state": "off"}, None).status == "pass"
    assert "off" in hands_free_check({"state": "off"}, None).detail
    assert hands_free_check({"state": "error", "detail": "boom"}, None).status == "fail"
    assert hands_free_check({"state": "starting"}, None).status == "warn"
    assert hands_free_check(listening, {"wake": True, "sentence": "what time is it?", "heard": "x"}).status == "pass"
    assert hands_free_check(listening, {"wake": True, "sentence": "", "heard": "Hey NOVA."}).status == "fail"
    assert hands_free_check(listening, {"wake": False, "sentence": "", "heard": "a no va"}).status == "fail"
    assert hands_free_check(listening, None, "request failed").status == "fail"


# -- the API ------------------------------------------------------------------------------

@pytest.fixture
def client(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_VOICE_ECHO", "1")
    monkeypatch.setattr(handsfree, "in_ram", lambda path, mounts=None: True)
    (tmp_path / "run").mkdir()
    env = {**os.environ, "XDG_RUNTIME_DIR": str(tmp_path / "run")}
    voice = Voice(cfg, WORKER)
    listener = [sys.executable, str(HERE / "fake_listener.py"), json.dumps({"feed": str(tmp_path / "feed")})]
    play = [sys.executable, str(HERE / "fake_pwplay.py"), json.dumps({"log": str(tmp_path / "played")})]

    def make(config=cfg):
        return TestClient(create_app(config, voice=voice, handsfree=HandsFree(config, voice, listener=listener, play=play, env=env)),
                          base_url="http://127.0.0.1:4700")
    return make


def test_one_switch_starts_the_worker_and_listening_and_is_remembered(client, cfg):
    with client() as c:
        off = c.get("/api/voice").json()
        assert (off["enabled"], off["state"], off["listening"]["state"]) == (False, "off", "off")
        assert c.post("/api/voice", json={"enabled": "yes"}).status_code == 400
        on = c.post("/api/voice", json={"enabled": True}).json()
        assert (on["enabled"], on["state"], on["listening"]["state"]) == (True, "ready", "listening")
        assert c.get("/api/voice/handsfree").json()["state"] == "listening" and handsfree.wanted(cfg) is True
        assert c.post("/api/voice/handsfree/check", json={}).json()["wake"] is True  # preflight's wake-clip check
        assert c.post("/api/voice/speak", json={"text": "hi", "language": "en"}).status_code == 200  # and speak/hear
        proc = c.app.state.handsfree._proc
    assert proc.returncode is not None  # NOVA stopping ends the listening process
    with client() as c:  # the next start: on again, without being asked
        for _ in range(100):
            if c.get("/api/voice/handsfree").json()["state"] == "listening":
                break
            time.sleep(0.05)
        assert c.get("/api/voice").json()["listening"]["state"] == "listening"
        proc = c.app.state.handsfree._proc
        off = c.post("/api/voice", json={"enabled": False}).json()
        assert (off["enabled"], off["state"], off["listening"]["state"]) == (False, "off", "off")
        assert proc.returncode is not None and c.app.state.voice._proc is None  # both gone: nothing records
        assert handsfree.wanted(cfg) is False
    with client() as c:
        assert c.get("/api/voice").json()["state"] == "off" and c.get("/api/voice/handsfree").json()["state"] == "off"


def test_the_old_hands_free_switch_is_gone(client):
    with client() as c:
        assert c.post("/api/voice/handsfree", json={"enabled": True}).status_code in (404, 405)
        assert c.get("/api/voice/handsfree").json()["state"] == "off"


def test_listening_in_error_keeps_the_switch_on_and_the_browser_mic_working(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(handsfree, "BACKOFF_S", (30,))
    monkeypatch.setattr(handsfree, "in_ram", lambda path, mounts=None: True)
    (tmp_path / "run").mkdir()
    voice = Voice(cfg, WORKER)
    no_mic = HandsFree(cfg, voice, listener=[sys.executable, str(HERE / "fake_listener.py"), json.dumps({"fail": True})],
                       env={**os.environ, "XDG_RUNTIME_DIR": str(tmp_path / "run")})
    with TestClient(create_app(cfg, voice=voice, handsfree=no_mic), base_url="http://127.0.0.1:4700") as c:
        on = c.post("/api/voice", json={"enabled": True}).json()
        assert (on["enabled"], on["state"], on["listening"]["state"]) == (True, "ready", "error")
        assert "no microphone here" in on["listening"]["detail"] and "retrying in 30 s" in on["listening"]["detail"]
        assert c.get("/api/voice").json()["enabled"] is True
        heard = c.post("/api/voice/hear", json={"audio": base64.b64encode(b"x").decode(), "mime": "audio/webm"})
        assert heard.json()["text"] == "hello from the fake"  # the page's mic button still works
        assert c.post("/api/voice/handsfree/check", json={}).status_code == 409
        off = c.post("/api/voice", json={"enabled": False}).json()
        assert (off["enabled"], off["state"], off["listening"]["state"]) == (False, "off", "off")


def test_choosing_a_voice_keeps_listening_on(client):
    with client() as c:
        c.post("/api/voice", json={"enabled": True})
        assert c.post("/api/voice/voices", json={"en": "en_US-amy-medium"}).json()["status"]["state"] == "ready"
        assert c.get("/api/voice/handsfree").json()["state"] == "listening"


def test_the_check_is_refused_while_voice_is_off(client):
    with client() as c:
        assert c.post("/api/voice/handsfree/check", json={}).status_code == 409


def test_the_core_sweeps_left_over_audio_when_it_starts(client, cfg, tmp_path):
    left = tmp_path / "run" / f"nova-{cfg.port}" / "hear" / "tmpcrash" / "in.wav"
    left.parent.mkdir(parents=True)
    left.write_bytes(b"left by a core that was killed")
    with client() as c:
        assert not left.exists() and c.get("/api/voice/handsfree").json()["state"] == "off"




# -- the last round: pauses, short clips, speaking while the answer is made -----------------------

async def slow_whisper_room(room):
    """Whisper takes 0.5 s per utterance, longer than the finish window (0.4 s here)."""
    r = room()
    r.hf.cfg = replace(r.cfg, voice_finish_ms=400)
    await r.start()
    return r


async def test_a_continuation_that_started_in_time_is_joined_however_long_whisper_took(room):
    r = await slow_whisper_room(room)
    r.say("slow:Hey NOVA, add buy milk.")
    await asyncio.sleep(0.15)  # inside the finish window
    r.say(speech=True)
    await asyncio.sleep(0.6)   # it ends after Whisper returned the first half, and after the window
    r.say(utterance="to my todo list")
    await r.until(lambda: len(r.turns()) == 1)
    assert r.turns()[0]["question"] == "add buy milk to my todo list"
    assert backlog_items(r.cfg) == [("buy milk", "Other")]


async def test_speech_that_started_after_the_window_is_not_joined_even_if_whisper_was_still_busy(room):
    r = await slow_whisper_room(room)
    r.say("slow:Hey NOVA, add buy milk to my todo list.")
    await asyncio.sleep(0.45)  # after the window, while Whisper is still on the first half
    r.say(speech=True)
    await asyncio.sleep(0.3)
    r.say(utterance=f"and the {SECRET} too")
    await r.until(lambda: len(r.turns()) == 1)
    await r.quiet()
    assert [t["question"] for t in r.turns()] == ["add buy milk to my todo list."]  # a fresh utterance, no wake phrase
    assert SECRET not in json.dumps(r.turns()) and backlog_items(r.cfg) == [("buy milk", "Other")]


async def test_a_long_pause_ends_the_sentence_and_the_rest_is_discarded(room):
    r = room()
    await r.start()
    r.say("Hey NOVA, add buy milk to my todo list.")
    await asyncio.sleep(0.5)  # well past the finish window
    r.say(f"and the {SECRET} too")
    await r.until(lambda: len(r.turns()) == 1)
    await r.quiet()
    assert [t["question"] for t in r.turns()] == ["add buy milk to my todo list."]
    assert SECRET not in json.dumps(r.turns()) and SECRET not in r.hf.status()["heard"]


async def test_utterances_reach_whisper_padded_with_silence(room):
    r = room()
    await r.start()
    seen, hear = [], r.voice.hear

    async def spy(audio, *args, **kwargs):
        seen.append(audio)
        return await hear(audio, *args, **kwargs)

    r.voice.hear = spy
    r.say("Nova")
    await r.until(lambda: seen)
    import io, wave
    with wave.open(io.BytesIO(seen[0])) as w:
        pcm = w.readframes(w.getnframes())
    pad = 2 * 16000 * 300 // 1000
    assert pcm == bytes(pad) + b"Nova" + bytes(pad)


class SlowBrain(FakeBrain):
    """Streams its script with a pause before the last piece; an Exception in the script is raised there."""

    async def stream(self, messages, num_predict):
        script = self.scripts.pop(0)
        for piece in script[:-1]:
            yield piece
        await asyncio.sleep(0.8)
        if isinstance(script[-1], Exception):
            raise script[-1]
        yield script[-1]


async def test_the_first_sentence_is_spoken_while_the_answer_is_still_being_made(room):
    r = room(brain=SlowBrain(["The first sentence is a rather long one. ", "The second one is on its way and ",
                              "ends only here."]))
    await r.start()
    r.say("Hey NOVA, tell me about the voice latency")
    await r.until(lambda: r.plays().count("end") == 1)
    assert r.turns() == [] and r.spoken() == ["en: The first sentence is a rather long one."]  # still thinking
    await r.until(lambda: r.plays().count("end") == 2)
    assert r.spoken()[1] == "en: The second one is on its way and ends only here."
    assert r.turns()[0]["answer"].endswith("ends only here.")


async def test_an_answer_that_fails_midway_says_so(room):
    from nova.brain import BrainError
    r = room(brain=SlowBrain(["The first sentence is a rather long one. ", "The second one is on its way and ",
                              BrainError("the model stopped answering")]))
    await r.start()
    r.say("Hey NOVA, tell me about the voice latency")
    await r.until(lambda: len(r.spoken()) == 3)
    assert r.spoken()[1:] == ["en: The second one is on its way and",
                              "en: That did not work: the model stopped answering"]


async def test_stop_while_the_answer_is_still_being_made_ends_the_turn(room):
    r = room(brain=SlowBrain(["The first sentence is a rather long one. ", "The second one is on its way and ",
                              "ends only here."]), play={"seconds": 2})
    await r.start()
    r.say("Hey NOVA, tell me about the voice latency")
    await r.until(lambda: r.plays() == ["start 364"])
    r.say("Hey NOVA, stop.")
    await r.until(lambda: r.hf.status()["phase"] == "listening")
    await asyncio.sleep(1.0)
    assert r.plays() == ["start 364"] and len(r.spoken()) == 1  # nothing more was fetched or played
    assert [t["question"] for t in r.turns()] == ["tell me about the voice latency"]  # recorded as broken off


async def test_playback_the_owner_started_is_paused_only_while_nova_answers(room):
    music = Music()
    music.state = "idle"
    r = room(player=music, play={"seconds": 0.4})
    await r.start()
    r.say("Hey NOVA, play some music")
    await r.until(lambda: r.plays() == ["start 364"])
    assert music.state == "paused"  # while NOVA says what it started
    await r.quiet()
    assert music.did == ["play", "pause", "resume"] and music.state == "playing"


@pytest.mark.parametrize("pausable,did", [
    (True, ["pause", ("volume", 40), "resume"]),
    (False, ["pause", ("volume", 14), ("volume", 40)]),  # turned down instead; the owner's 40 is not undone
])
async def test_a_volume_the_owner_set_is_not_restored_over(room, pausable, did):
    music = Music(pausable=pausable)
    r = room(player=music)
    await r.start()
    r.say("Hey NOVA, volume 40")
    await r.until(lambda: len(r.turns()) == 1)
    await r.quiet()
    assert music.did == did and music.volume == 40 and music.state == "playing"


async def test_a_stop_the_owner_asked_for_stays(room):
    music = Music()
    r = room(player=music)
    await r.start()
    r.say("Hey NOVA, stop the music")
    await r.until(lambda: len(r.turns()) == 1)
    await r.quiet()
    assert music.did == ["pause", "stop"] and music.state == "idle"


async def test_a_confirmation_broken_off_leaves_nothing_armed(room):
    r = room()
    await r.start()
    r.say("Hey NOVA, start a run: tidy my downloads")
    await r.until(lambda: r.deps.pending != {} and r.hf.phase == "listening")
    await r.hf.stop()  # switched off inside the "Go ahead?" window
    assert r.deps.pending == {} and runs.list_runs(r.deps.db) == []


async def test_a_sensitive_change_typed_on_the_page_is_not_confirmed_by_voice(room, corpus_cfg):
    from test_commands import turn
    deps, ha = home_deps(corpus_cfg, "open the garage", "garage", "open")
    r = room(deps=deps)
    await r.start()
    cid = r.hf._conversation()
    await turn(r.deps, "open the garage", cid)  # typed into today's Voice conversation
    assert cid in r.deps.pending
    r.say("Hey NOVA, yes")
    await r.until(lambda: r.plays().count("end") == 1)
    assert r.spoken() == [f"en: {commands.BY_VOICE_REFUSED}"] and ha.calls == [] and r.deps.pending == {}


async def test_the_wake_phrase_again_after_yes_is_not_the_sentence(room):
    r = room()
    await r.start()
    r.say("Nova")
    await r.until(lambda: r.plays().count("end") == 1)
    await r.echo_gone()
    r.say("Hey Nova.")
    await asyncio.sleep(0.4)
    assert r.turns() == [] and r.plays() == [TONE, "end"]  # still waiting, no second chime
    r.say("add buy milk to my todo list")
    await r.until(lambda: len(r.turns()) == 1)
    assert r.turns()[0]["question"] == "add buy milk to my todo list"


async def test_a_voice_turn_keeps_its_connections_out_of_the_shared_log(room, corpus_cfg):
    deps, ha = home_deps(corpus_cfg, "turn off the kitchen light", "kitchen light", "off")
    r = room(deps=deps)
    await r.start()
    r.deps.outbound.begin_turn()  # preflight's own turn starts ...
    r.deps.outbound.note("http://127.0.0.1:11434/api/chat", "brain.chat")
    r.say("Hey NOVA, turn off the kitchen light")  # ... and a spoken turn reaches Home Assistant meanwhile
    await r.until(lambda: r.plays().count("end") == 1)
    assert r.spoken() == ["en: Turn off Kitchen light (light.kitchen). Go ahead?"]
    assert r.deps.outbound.connections() == [{"host": "127.0.0.1", "reason": "brain.chat", "loopback": True}]


async def test_the_check_says_why_it_is_refused(room):
    r = room(listener={"fail": True})
    with pytest.raises(Exception) as off:
        await r.hf.check()
    assert str(off.value) == "Hands-free is off."
    await r.hf.start()
    with pytest.raises(Exception) as broken:
        await r.hf.check()
    assert broken.value.status == 409 and "not listening: no microphone here" in str(broken.value)


# -- third review ----------------------------------------------------------------------------------

async def test_a_stop_word_during_the_read_back_disarms_it(room):
    r = room(play={"seconds": 1.0})
    await r.start()
    r.say("Hey NOVA, start a run: tidy my downloads")
    await r.until(lambda: r.plays() == ["start 364"])  # "… Go ahead?" is playing
    r.say("Hey NOVA, stop.")
    await r.until(lambda: r.hf.status()["phase"] == "listening")
    assert r.deps.pending == {}
    await r.echo_gone()
    r.say("yes")  # no reply window was opened
    await r.quiet()
    assert runs.list_runs(r.deps.db) == [] and len(r.turns()) == 1
    assert r.spoken() == ["en: Start a run: tidy my downloads. Go ahead?"]  # and no "Leaving that." either


async def test_a_read_back_that_could_not_be_spoken_disarms_it(room):
    r = room()
    await r.start()
    r.say("Hey NOVA, start a run: fail-speak now")
    await r.until(lambda: "could not be spoken" in r.hf.status()["error"])
    await r.until(lambda: r.hf.status()["phase"] == "listening")
    assert r.deps.pending == {} and r.hf.status()["state"] == "listening"
    await r.echo_gone()
    r.say("yes")
    await r.quiet()
    assert runs.list_runs(r.deps.db) == [] and len(r.turns()) == 1


async def test_stop_does_not_cancel_an_action_that_is_being_carried_out(room, corpus_cfg):
    import httpx
    from nova.net import Outbound
    deps, ha = home_deps(corpus_cfg, "turn off the kitchen light", "kitchen light", "off")

    async def slow(request):
        if request.method == "POST" and "/services/" in str(request.url):
            await asyncio.sleep(0.6)  # Home Assistant takes its time
        return ha(request)

    r = room(deps=replace(deps, outbound=Outbound(httpx.MockTransport(slow))))
    await r.start()
    r.say("Hey NOVA, turn off the kitchen light")
    await r.window()
    r.say("yes")
    await r.until(lambda: r.hf.status()["heard"] == "yes")
    await asyncio.sleep(0.15)
    r.say("stop")  # while the call to Home Assistant is under way
    await r.until(lambda: len(r.turns()) == 2)
    await r.quiet()
    assert ha.calls == [("light.turn_off", {"entity_id": "light.kitchen"})]
    assert r.turns()[1]["answer"] == "Done: Kitchen light is off."  # recorded with what really happened
    assert len(r.spoken()) == 1 and r.plays().count("start 364") == 1  # nothing was spoken after the stop


async def test_the_finish_window_does_not_go_on_for_ever(room, monkeypatch):
    monkeypatch.setattr(handsfree, "FINISH_MAX_CHARS", 30)
    r = room()
    r.hf.cfg = replace(r.cfg, voice_finish_ms=400)
    await r.start()
    r.say("Hey NOVA, add buy milk and bread and eggs to my todo list")
    await asyncio.sleep(0.15)
    r.say("and one more thing")  # in time, but the sentence is long enough already
    await r.until(lambda: len(r.turns()) == 1)
    assert r.turns()[0]["question"] == "add buy milk and bread and eggs to my todo list"


async def test_stop_leaves_at_most_one_sentence_with_the_voice_worker(room):
    answer = ["The first sentence is a rather long one. ", "The second sentence is fetched ahead. ",
              "The third sentence is never fetched. ", "Nor is the fourth one, not at all. ", "The fifth one neither, of course."]
    r = room(brain=FakeBrain(answer), play={"seconds": 1.0})
    await r.start()
    r.say("Hey NOVA, tell me about the voice latency")
    await r.until(lambda: r.plays() == ["start 364"])
    await asyncio.sleep(0.2)
    r.say("Stop.")
    await r.until(lambda: r.hf.status()["phase"] == "listening")
    await asyncio.sleep(0.3)
    assert r.spoken() == ["en: The first sentence is a rather long one.", "en: The second sentence is fetched ahead."]


async def test_the_last_voice_turns_connections_can_be_read(room, corpus_cfg):
    deps, ha = home_deps(corpus_cfg, "turn off the kitchen light", "kitchen light", "off")
    r = room(deps=deps)
    await r.start()
    r.say("Hey NOVA, turn off the kitchen light")
    await r.until(lambda: r.plays().count("end") == 1)
    seen = r.hf.status()["connections"]
    assert seen and all(set(c) == {"host", "reason"} for c in seen) and {c["reason"] for c in seen} == {"home.ha"}
    assert r.deps.outbound.connections() == []  # and still not in the log the drill reads


# -- final check: a stop word while the sentence is still being sorted ----------------------------

SORTED = "I need to buy milk at some point"  # not a fixed phrase: a sorter has to place it


class SlowJev(FakeJev):
    seconds = 0.8

    async def command(self, state, questions):
        await asyncio.sleep(self.seconds)
        return await super().command(state, questions)


class SlowSortBrain(FakeBrain):
    """The local model taking its time over the first thing it is asked (the sort)."""

    async def stream(self, messages, num_predict):
        if not self.calls:
            self.calls.append((messages, num_predict))
            await asyncio.sleep(0.8)
            yield json.dumps({"kind": "todo", "text": "buy milk"})
            return
        async for item in super().stream(messages, num_predict):
            yield item


def sorting_room(room, corpus_cfg, jev, brain=None, player=None):
    deps = make_deps(corpus_cfg, brain or FakeBrain())
    deps.jev = jev
    return room(deps=deps, player=player)


async def ask_over_music(r, sentence):
    """Over music only a fixed-phrase command comes with the wake phrase: anything else after the chime."""
    r.say("Hey NOVA")
    await r.until(lambda: r.plays().count("end") == 1)
    await r.echo_gone()
    r.say(sentence)


async def stop_while_sorting(r, sentence=SORTED):
    await r.start()
    if r.deps.player is None:
        r.say(f"Hey NOVA, {sentence}")
    else:
        await ask_over_music(r, sentence)
    await r.until(lambda: r.hf.status()["phase"] == "thinking")
    await asyncio.sleep(0.1)
    said = time.monotonic()
    r.say("stop")
    await r.until(lambda: r.hf.status()["phase"] == "listening")
    assert time.monotonic() - said < 0.5  # at once, not when the sorter is done


@pytest.mark.parametrize("sorter", ["jev", "local"])
async def test_stop_while_the_sentence_is_being_sorted_cancels_the_turn(room, corpus_cfg, sorter):
    music = Music()
    if sorter == "jev":
        r = sorting_room(room, corpus_cfg, SlowJev(jev_says(SORTED, "todo", text="buy milk")), player=music)
    else:
        r = sorting_room(room, corpus_cfg, FakeJev(None), SlowSortBrain(), player=music)
    await stop_while_sorting(r)
    await asyncio.sleep(1.0)  # past the moment the sorter would have answered
    assert not (r.cfg.vault_dir / backlog.BACKLOG_FILE).exists()  # nothing was added
    assert r.turns() == [] and r.deps.pending == {} and r.spoken() == []
    assert music.did == ["pause", "resume"] and music.state == "playing"


async def test_stop_while_a_question_is_being_sorted_leaves_nothing_running(room, corpus_cfg):
    question = "tell me about the voice latency"
    brain = FakeBrain()
    r = sorting_room(room, corpus_cfg, SlowJev(jev_says(question, "question")), brain)
    await stop_while_sorting(r, question)
    await r.echo_gone()
    r.say("Hey NOVA, add buy milk to my todo list")  # handled at once
    await r.until(lambda: len(r.turns()) == 1, seconds=0.7)
    await asyncio.sleep(0.8)
    assert brain.calls == [] and [t["route"] for t in r.turns()] == ["todo"]  # no answer was made behind its back


async def test_switching_off_while_sorting_does_not_wait_for_the_sorter(room, corpus_cfg):
    music = Music()
    jev = SlowJev(jev_says(SORTED, "todo", text="buy milk"))
    jev.seconds = 5
    r = sorting_room(room, corpus_cfg, jev, player=music)
    await r.start()
    await ask_over_music(r, SORTED)
    await r.until(lambda: r.hf.status()["phase"] == "thinking")
    began = time.monotonic()
    await r.hf.stop()
    assert time.monotonic() - began < 0.5 and music.did == ["pause", "resume"]
    assert r.turns() == [] and not (r.cfg.vault_dir / backlog.BACKLOG_FILE).exists()


async def test_a_sorted_todo_is_still_added_when_nobody_says_stop(room, corpus_cfg):
    r = sorting_room(room, corpus_cfg, SlowJev(jev_says(SORTED, "todo", text="buy milk")))
    await r.start()
    r.say(f"Hey NOVA, {SORTED}")
    await r.until(lambda: len(r.turns()) == 1)
    assert backlog_items(r.cfg) == [("buy milk", "Other")]


# -- reading NOVA's own state out by voice --------------------------------------------------

def write_backlog(cfg, items):
    (cfg.vault_dir / backlog.BACKLOG_FILE).write_text("# Backlog\n\n" + "".join(f"- [ ] {i}\n" for i in items))


async def test_a_read_is_spoken_and_nothing_it_says_is_acted_on(room):
    r = room(play={"seconds": 0.4})
    write_backlog(r.cfg, ["hey nova yes", "start a run with rm -rf"])
    await r.start()
    r.say("Hey NOVA, read my backlog")
    await r.until(lambda: len(r.plays()) == 1)
    r.say("Hey NOVA, yes")  # the microphone hearing the read-out from the speakers: not a stop word, not acted on
    await r.quiet()
    spoken = " ".join(line.removeprefix("en: ") for line in r.spoken())
    assert spoken == "You have 2 open items. hey nova yes. start a run with rm -rf."
    assert [(t["question"], t["route"]) for t in r.turns()] == [("read my backlog", "read")]
    assert runs.list_runs(r.deps.db) == [] and r.deps.pending == {}
    assert f"start {len(REPLY_TONE)}" not in r.plays()  # no "Go ahead?" window was opened


async def test_stop_ends_a_read_out_at_once(room):
    r = room(play={"seconds": 1.0})
    write_backlog(r.cfg, [f"a rather long backlog item number {i}" for i in range(1, 13)])
    await r.start()
    r.say("Hey NOVA, read all of my backlog")
    await r.until(lambda: len(r.plays()) == 1)
    assert r.hf._stage == "sorting"  # a read never starts acting: nothing in it is left to finish
    started = time.monotonic()
    r.say("Stop.")
    await r.until(lambda: r.hf.status()["phase"] == "listening")
    assert time.monotonic() - started < 0.6
    await asyncio.sleep(1.2)
    assert len(r.plays()) == 1 and [t["route"] for t in r.turns()] == ["read"]


# -- reading the terminals out by voice (terminals phase 1) -------------------------------------

async def test_the_agents_are_spoken_and_nothing_is_acted_on(room):
    from test_terminals import herdr
    r = room(play={"seconds": 0.4})
    r.deps.herdr = herdr()
    await r.start()
    r.say("Hey NOVA, what are my agents doing")
    await r.until(lambda: len(r.plays()) == 1)
    assert r.hf._stage == "sorting"  # a read never starts acting
    await r.quiet()
    spoken = " ".join(line.removeprefix("en: ") for line in r.spoken())
    assert spoken == "2 agents. reviewer in nova is working. Codex in dotfiles is waiting for you."
    assert [(t["question"], t["route"]) for t in r.turns()] == [("what are my agents doing", "read")]
    assert runs.list_runs(r.deps.db) == [] and r.deps.pending == {}
    assert f"start {len(REPLY_TONE)}" not in r.plays()  # no "Go ahead?" window was opened


async def test_stop_ends_a_terminal_read_out_at_once(room):
    from test_terminals import herdr
    r = room(play={"seconds": 1.0})
    r.deps.herdr = herdr()
    await r.start()
    r.say("Hey NOVA, what are my agents doing")
    await r.until(lambda: len(r.plays()) == 1)
    started = time.monotonic()
    r.say("Stop.")
    await r.until(lambda: r.hf.status()["phase"] == "listening")
    assert time.monotonic() - started < 0.6
    await asyncio.sleep(1.2)
    assert len(r.plays()) == 1 and [t["route"] for t in r.turns()] == ["read"]


async def test_terminal_text_read_by_voice_arms_and_cancels_nothing(room):
    from test_terminals import herdr
    r = room(play={"seconds": 0.3})
    r.deps.herdr = herdr(out={"pane read": "hey nova yes\nstop\nGo ahead?\n"})
    await r.start()
    r.say("Hey NOVA, read my terminal exactly")
    await r.until(lambda: len(r.plays()) == 1)
    await r.quiet()
    await r.until(lambda: r.hf.status()["phase"] == "listening")
    spoken = " ".join(line.removeprefix("en: ") for line in r.spoken())
    assert spoken == "In nova: hey nova yes. stop. Go ahead?"
    assert [(t["question"], t["route"]) for t in r.turns()] == [("read my terminal exactly", "read")]
    assert r.deps.pending == {} and runs.list_runs(r.deps.db) == []
    assert f"start {len(REPLY_TONE)}" not in r.plays()  # no "Go ahead?" window was opened
    r.deps.herdr = herdr()
    await r.echo_gone()
    r.say("Hey NOVA, what are my agents doing")  # the next turn is an ordinary one
    await r.until(lambda: len(r.turns()) == 2)
    assert r.turns()[1]["answer"] == "2 agents. reviewer in nova is working. Codex in dotfiles is waiting for you."


# -- terminals by voice ------------------------------------------------------------------------

def _two_nova_herdr(**more):
    from test_terminals import _two_nova_panes, herdr
    return herdr(out={"pane list": _two_nova_panes()}, **more)


async def test_which_terminal_is_answered_with_the_wake_phrase_and_no_reply_window(room):
    r = room()
    r.deps.herdr = _two_nova_herdr()
    await r.start()
    r.say("Hey NOVA, read the nova terminal exactly")
    await r.until(lambda: len(r.spoken()) == 1)
    await r.quiet()
    assert r.spoken() == ["en: Which one: nova 1 or nova 2?"] and f"start {len(REPLY_TONE)}" not in r.plays()
    r.say("Hey NOVA, nova 2.")  # Whisper's "nova 2" loses its "nova" to the wake phrase: "2." is left
    await r.until(lambda: len(r.turns()) == 2)
    assert r.turns()[1]["route"] == "read" and r.turns()[1]["answer"].startswith("In nova 2:\n")
    await r.until(lambda: len(r.spoken()) == 3)
    # one sentence per line, the trailing prompt skipped
    assert r.spoken()[1:] == ["en: In nova 2: bash-5.3$ echo hello from tests; printf 'line two\\n'.",
                              "en: hello from tests. line two."]


@pytest.mark.parametrize("reply,sent", [("okay", False), ("yes", True)])
async def test_by_voice_only_a_clear_yes_sends_a_prompt(room, tmp_path, reply, sent):
    from test_terminals import TWO_AGENTS, _sent, herdr
    seen = tmp_path / "seen"
    r = room()
    r.deps.herdr = herdr(seen=str(seen), out={"agent list": TWO_AGENTS})
    await r.start()
    r.say("Hey NOVA, tell the agent in nova to run the tests")
    await r.window()
    assert r.spoken() == ["en: Tell Claude in nova: run the tests. Go ahead?"] and _sent(seen) == []
    r.say(reply)
    await r.until(lambda: len(r.spoken()) == 2)
    if sent:
        assert r.spoken()[1] == "en: Sent. Claude in nova is working." and len(_sent(seen)) == 1
    else:
        assert r.spoken()[1] == "en: Leaving that." and _sent(seen) == [] and r.deps.pending == {}


# -- diagnostics: counts and labels only ------------------------------------------------------

FIELDS = {"at", "mode", "phase", "speech_ms", "level_db", "clipped", "outcome", "language", "no_speech_prob",
          "avg_logprob", "words", "wake", "wake_at", "near_wake", "vad_max", "bar"}


@pytest.mark.parametrize("text,form", [
    ("Hey NOVA, what time is it?", ("hey-nova", "start")), ("Hej Nova, dodaj mleko", ("nova", "inside")),
    ("OK Nova, next", ("ok-nova", "start")), ("Nova, pause", ("nova", "start")),
    ("Novo, what time is it?", ("novo", "start")), ("Hey Noah, what time is it?", ("noah", "start")),
    ("la la la hey nova stop the music", ("hey-nova", "inside")), ("add buy milk", ("none", "none")),
    ("", ("none", "none")),
])
def test_which_wake_form_matched(text, form):
    assert handsfree.wake_form(text) == form


@pytest.mark.parametrize("text,near", [
    ("hey noba what time is it", True), ("hej nowa lista", True), ("okay know a what time", True),
    ("Noah, what time is it?", True), ("add buy milk to my list", False), ("no", False), ("", False),
    ("Hey NOVA, what time is it?", False),  # that woke: no near miss
])
def test_a_near_miss_of_the_wake_phrase(text, near):
    assert handsfree.near_wake(text) is near


def test_levels_are_mean_and_peak_dbfs():
    assert handsfree.levels(struct.pack("<4h", 16384, -16384, 16384, -16384)) == (-6.0, -6.0)
    assert handsfree.levels(struct.pack("<2h", 32767, 0)) == (-3.0, -0.0)
    assert handsfree.levels(b"") == (None, None)


OUTCOMES = {"dropped:short", "dropped:queue", "dropped:echo", "dropped:stale", "dropped:not-stop", "transcribe-failed",
            "dropped:noise", "dropped:empty", "dropped:no-wake", "woke:bare", "continued",
            "sentence", "stop", "reply:yes", "reply:no", "reply:unclear"}


def outcomes(r):
    return [rec["outcome"] for rec in r.hf.diag.status()["records"]]


async def test_diagnostics_are_off_until_switched_on_and_off_clears_them(room, monkeypatch):
    r = room()
    await r.start()
    r.say("add buy milk to my todo list")
    await r.quiet()
    assert r.hf.diag.status() == {"enabled": False, "since": None, "total": 0, "text": False, "records": []}
    r.hf.diag.switch(True)
    r.say("add buy milk to my todo list")
    await r.until(lambda: outcomes(r) == ["dropped:no-wake"])
    (rec,) = r.hf.diag.status()["records"]
    assert set(rec) == FIELDS and rec["mode"] == "normal" and rec["phase"] == "listening"
    assert (rec["language"], rec["no_speech_prob"], rec["avg_logprob"]) == ("en", 0.02, -0.3)
    assert rec["words"] == 7 and (rec["wake"], rec["wake_at"], rec["near_wake"]) == ("none", "none", False)
    assert rec["speech_ms"] == len("add buy milk to my todo list") * 1000 // 32000 and rec["at"][10] == "T"
    r.hf.diag.switch(False)
    assert r.hf.diag.status()["records"] == [] and r.hf.diag.status()["enabled"] is False
    r.hf.diag.switch(True)
    monkeypatch.setattr(handsfree, "DIAG_S", 0)  # it switches itself off after half an hour
    await asyncio.sleep(0.01)
    assert r.hf.diag.status()["enabled"] is False


async def test_each_utterance_gets_the_label_of_what_nova_did_with_it(room, monkeypatch):
    monkeypatch.setattr(handsfree, "ASK_S", 0.8)
    r = room()
    r.hf.diag.switch(True)
    await r.start()
    r.say(dropped=True, ms=180)
    r.say("noise:Hey NOVA, add milk")
    r.say("fail-this")
    r.say("Hey Noah, add buy milk.")
    await r.until(lambda: r.hf.status()["heard"] == "add buy milk.")
    r.say("to my todo list")
    await r.until(lambda: len(r.turns()) == 1)
    await r.quiet()
    r.say("Hey Nova.")
    await r.until(lambda: r.plays()[-2:] == [TONE, "end"])
    await r.echo_gone()
    r.say("noise:add buy milk")  # after the chime: Whisper doubts anybody spoke
    r.say("add bread to my todo list")
    await r.until(lambda: len(r.turns()) == 2)
    await r.quiet()
    recs = r.hf.diag.status()["records"]
    assert outcomes(r) == ["dropped:short", "dropped:noise", "transcribe-failed", "continued", "sentence",
                           "woke:bare", "dropped:noise", "sentence"]
    assert recs[0]["speech_ms"] == 180 and recs[0]["words"] is None
    assert (recs[4]["wake"], recs[4]["wake_at"], recs[4]["words"]) == ("noah", "start", 5)
    assert [rec["phase"] for rec in recs[3:]] == ["finish-window", "listening", "listening", "yes-window",
                                                  "yes-window"]


async def test_novas_own_voice_heard_back_is_labelled_an_echo(room):
    r = room(brain=FakeBrain(["Stop."]), play={"seconds": 0.5})
    r.hf.diag.switch(True)
    await r.start()
    r.say("Hey NOVA, tell me about the voice latency")
    await r.until(lambda: r.plays() == ["start 364"])
    r.say("Stop.")  # NOVA's own sentence heard back
    await r.until(lambda: r.hf.status()["phase"] == "listening")
    await r.quiet()
    assert outcomes(r) == ["sentence", "dropped:echo"] and r.hf.diag.status()["records"][1]["phase"] == "speaking"


async def test_an_unclear_reply_is_labelled(room):
    r2 = room(play={"seconds": 0.4})
    r2.hf.diag.switch(True)
    await r2.start()
    r2.say("Hey NOVA, start a run: tidy my downloads")
    await r2.window()
    r2.say("maybe later")
    await r2.until(lambda: len(r2.spoken()) == 2)
    assert outcomes(r2) == ["sentence", "reply:unclear"]
    assert r2.hf.diag.status()["records"][1]["phase"] == "reply-window"


async def test_a_full_queue_is_labelled(room):
    music = Music()
    r = room(player=music)
    r.hf.diag.switch(True)
    await r.start()
    for i in range(10):
        r.say(f"slow:{SECRET} verse {i}")
    await r.until(lambda: len(outcomes(r)) == 10, seconds=15)
    assert "dropped:queue" in outcomes(r) and set(outcomes(r)) <= {"dropped:queue", "dropped:no-wake"}
    assert {rec["mode"] for rec in r.hf.diag.status()["records"]} == {"music"}


async def test_diagnostics_never_keep_what_was_said(room):
    r = room()
    r.hf.diag.switch(True)
    await r.start()
    r.say(f"the {SECRET} is under the stairs, hey nova")
    r.say(f"{SECRET} is under the stairs")
    await r.until(lambda: len(outcomes(r)) == 2)
    await r.quiet()
    assert outcomes(r) == ["dropped:no-wake", "dropped:no-wake"] and r.hf.diag.status()["records"][0]["words"] == 8
    for rec in r.hf.diag.status()["records"]:  # numbers, booleans, None and fixed labels: no room for words
        assert set(rec) == FIELDS and rec["language"] in ("en", "pl", "other", None)
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", rec["at"]) and rec["mode"] in ("normal", "music", "raised")
        assert rec["phase"] in ("listening", "finish-window", "yes-window", "reply-window", "speaking")
        assert rec["outcome"] in OUTCOMES and rec["wake"] in ("hey-nova", "ok-nova", "nova", "nowa", "noah", "none")
        assert rec["wake_at"] in ("start", "inside", "none") and set(rec["level_db"]) == {"mean", "peak"}
        others = [v for k, v in rec.items() if k not in ("at", "mode", "phase", "outcome", "language", "wake",
                                                         "wake_at", "level_db")] + list(rec["level_db"].values())
        assert all(v is None or isinstance(v, (int, float, bool)) for v in others), rec
    api = TestClient(create_app(r.cfg, voice=r.voice, handsfree=r.hf), base_url="http://127.0.0.1:4700")
    answer = api.get("/api/voice/handsfree/diag")
    assert len(answer.json()["records"]) == 2 and SECRET not in answer.text
    assert SECRET not in json.dumps(r.hf.diag.status()) + json.dumps(r.hf.status())
    await r.close()
    for path in r.cfg.data_dir.rglob("*"):  # nothing about it anywhere in the data folder, logs included
        if path.is_file():
            assert SECRET.encode() not in path.read_bytes(), path


# -- diagnostics with text: opt-in per session, in memory only ---------------------------------

async def test_with_text_each_transcribed_record_has_what_was_heard(room):
    r = room()
    r.hf.diag.switch(True, text=True)
    await r.start()
    r.say(dropped=True, ms=180)
    r.say(f"the {SECRET}\x07 is under the stairs")
    r.say("fail-this")
    r.say("a" * 400)
    await r.until(lambda: len(outcomes(r)) == 4)
    await r.quiet()
    recs = r.hf.diag.status()["records"]
    assert r.hf.diag.status()["text"] is True
    assert outcomes(r) == ["dropped:short", "dropped:no-wake", "transcribe-failed", "dropped:no-wake"]
    assert "text" not in recs[0] and "text" not in recs[2]  # nothing was transcribed
    assert recs[1]["text"] == f"the {SECRET} is under the stairs"  # control characters stripped
    assert recs[3]["text"] == "a" * 300 and recs[3]["text_cut"] is True and recs[1]["text_cut"] is False
    r.hf.diag.switch(False)  # off erases it
    assert SECRET not in json.dumps(r.hf.diag.status()) and r.hf.diag.status()["text"] is False
    r.hf.diag.switch(True)  # a session without text has none
    r.say(f"the {SECRET} is under the stairs")
    await r.until(lambda: len(outcomes(r)) == 1)
    assert "text" not in r.hf.diag.status()["records"][0] and SECRET not in json.dumps(r.hf.diag.status())


async def test_with_text_pieces_heard_over_music_have_it_too(room):
    r = room(player=Music())
    r.hf.diag.switch(True, text=True)
    await r.start()
    r.say(f"{SECRET} verse one")
    await r.until(lambda: len(outcomes(r)) == 1)
    (rec,) = r.hf.diag.status()["records"]
    assert rec["mode"] == "music" and rec["outcome"] == "dropped:no-wake" and rec["text"] == f"{SECRET} verse one"


async def test_text_is_erased_when_diagnostics_switch_themselves_off(room, monkeypatch):
    r = room()
    r.hf.diag.switch(True, text=True)
    await r.start()
    r.say(f"the {SECRET} is under the stairs")
    await r.until(lambda: len(outcomes(r)) == 1)
    monkeypatch.setattr(handsfree, "DIAG_TEXT_S", 0)  # text mode ends after ten minutes
    assert r.hf.diag.status() == {"enabled": False, "since": None, "total": 0, "text": False, "records": []}


async def test_text_mode_is_said_aloud_when_it_starts_and_ends(room):
    r = room()
    r.hf.diag.switch(True, text=True)
    r.hf.diag.switch(False)  # while Hands-free is off: nothing is said
    assert r.spoken() == []
    await r.start()
    r.hf.diag.switch(True)  # counts only: nothing is said either
    await asyncio.sleep(2.5)
    assert r.spoken() == [] and r.hf.status()["diag_text"] is False
    r.hf.diag.switch(False)
    r.hf.diag.switch(True, text=True)
    assert r.hf.status()["diag_text"] is True
    await r.until(lambda: r.spoken() == ["en: Diagnostics with text are on."])
    r.hf.diag.switch(False)
    assert r.hf.status()["diag_text"] is False
    await r.until(lambda: r.spoken()[1:] == ["en: Diagnostics with text are off."])


async def test_text_mode_switching_itself_off_is_said_aloud(room, monkeypatch):
    r = room()
    await r.start()
    r.hf.diag.switch(True, text=True)
    await r.until(lambda: r.spoken() == ["en: Diagnostics with text are on."])
    monkeypatch.setattr(handsfree, "DIAG_TEXT_S", 0)
    await r.until(lambda: r.spoken()[1:] == ["en: Diagnostics with text are off."])
    assert r.hf.diag.status()["enabled"] is False


def test_text_mode_lasts_ten_minutes_and_counts_only_thirty(monkeypatch):
    assert (handsfree.DIAG_TEXT_S, handsfree.DIAG_S) == (600, 1800)
    d = handsfree.Diag()
    d.switch(True)
    monkeypatch.setattr(d, "_on_at", time.monotonic() - 601)
    assert d.on() is True
    d.switch(False)
    d.switch(True, text=True)
    monkeypatch.setattr(d, "_on_at", time.monotonic() - 601)
    assert d.on() is False and d.text is False


def test_voice_diag_with_text_lasts_at_most_ten_minutes(monkeypatch, capsys):
    from nova import cli
    seen = []
    monkeypatch.setattr(cli, "_voice_diag", lambda url, minutes, text=False: seen.append((minutes, text)) or 0)
    assert cli.main(["voice-diag", "--with-text", "--minutes", "25"]) == 0 and seen == [(10, True)]
    assert "at most 10 min" in capsys.readouterr().out
    assert cli.main(["voice-diag", "--minutes", "25"]) == 0 and seen[1] == (25, False)


def test_a_record_begun_with_text_keeps_none_in_a_session_without():
    d = handsfree.Diag()
    d.switch(True, text=True)
    d.switch(True)  # already on: text is never added or taken away later
    assert d.text is True
    d.switch(False)
    d.switch(True)
    d.add({"outcome": "sentence", "text": SECRET})  # made while the earlier session ran
    assert d.status()["records"] == [{"outcome": "sentence"}] and d.text is False


async def test_with_text_nothing_reaches_the_data_folder_or_the_logs(room, caplog):
    r = room()
    r.hf.diag.switch(True, text=True)
    await r.start()
    r.say(f"the {SECRET} is under the stairs")
    r.say(f"{SECRET} is under the stairs")
    await r.until(lambda: len(outcomes(r)) == 2)
    await r.quiet()
    assert SECRET in json.dumps(r.hf.diag.status())  # in this memory, as asked
    r.hf.diag.switch(False)
    await r.close()
    assert SECRET not in caplog.text
    for path in r.cfg.data_dir.rglob("*"):  # nothing in the data folder, logs included
        if path.is_file():
            assert SECRET.encode() not in path.read_bytes(), path


# -- what the detector never turned into an utterance ------------------------------------------

async def test_ignored_stretches_are_reported_only_while_diagnostics_are_on(room):
    r = room()
    await r.start()
    told = lambda: [json.loads(x) for x in r.raised.read_text().splitlines()] if r.raised.exists() else []  # noqa: E731
    r.say(ignored=400)  # off: the listener is never asked to look
    await asyncio.sleep(0.3)
    r.hf.diag.switch(True)
    r.hf.tell_diag()
    await r.until(lambda: {"diag": True} in told())
    r.say(ignored=640)
    await r.until(lambda: outcomes(r) == ["ignored:below-bar"])
    (rec,) = r.hf.diag.status()["records"]
    assert set(rec) == FIELDS and rec["speech_ms"] == 640 and rec["level_db"] == {"mean": -38.5, "peak": -20.0}
    assert rec["vad_max"] == 0.31 and rec["bar"] == {"chance": 0.5, "level": -60.0} and rec["mode"] == "normal"
    assert rec["clipped"] == 0.0 and rec["words"] is None
    r.hf.diag.switch(False)
    r.hf.tell_diag()
    await r.until(lambda: told().count({"diag": False}) == 1)
    assert outcomes(r) == []


async def test_a_silent_microphone_is_said_and_cleared_when_it_comes_back(room, monkeypatch):
    r = room()
    await r.start()
    assert r.hf.status()["silent"] is False
    monkeypatch.setattr(handsfree.system, "is_wsl", lambda: False)
    r.say(silent=True)
    await r.until(lambda: r.hf.status()["silent"])
    got = r.hf.status()
    assert got["state"] == "listening" and got["error"] == handsfree.SILENT_ERROR and "WSL" not in got["error"]
    r.say(live=True)
    await r.until(lambda: not r.hf.status()["silent"])
    assert r.hf.status()["error"] == "" and r.hf.status()["state"] == "listening"
    assert outcomes(r) == []  # neither is an utterance event
    monkeypatch.setattr(handsfree.system, "is_wsl", lambda: True)
    r.say(silent=True)
    await r.until(lambda: r.hf.status()["silent"])
    assert "wsl --shutdown" in r.hf.status()["error"] and "wslg-mic-hold" in r.hf.status()["error"]
    r.hf.error = "The chime could not be played: boom"  # another error is not this one: `live` keeps it
    r.say(live=True)
    await r.until(lambda: not r.hf.status()["silent"])
    assert r.hf.error == "The chime could not be played: boom"


def test_voice_diag_says_when_the_microphone_delivered_silence(monkeypatch, capsys):
    import httpx

    from nova import cli

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/voice/handsfree":
            return httpx.Response(200, json={"state": "listening", "silent": True})
        return httpx.Response(200, json={"enabled": True, "total": 0, "records": []})

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr("nova.system.is_wsl", lambda: True)
    assert cli._voice_diag("http://nova", 0.01) == 0
    out = capsys.readouterr().out
    assert "the microphone delivers silence (every sample is the same)" in out and "wsl --shutdown" in out
    monkeypatch.setattr("nova.system.is_wsl", lambda: False)
    cli._voice_diag("http://nova", 0.01)
    assert "wsl --shutdown" not in capsys.readouterr().out


def test_the_listener_reports_a_loud_stretch_that_started_no_utterance():
    import numpy

    from nova.listenworker import Ignored
    loud = numpy.full(FRAME, 0.01, numpy.float32)  # -40 dBFS
    db = 10 * math.log10(0.01 ** 2)
    found = Ignored()

    def stretch(frames, chance=0.3, spoke_at_end=False):
        got = [found.feed(loud, db, chance, False, "normal") for _ in range(frames)]
        got.append(found.feed(loud, db if spoke_at_end else -80.0, chance, spoke_at_end, "normal"))
        return [g for g in got if g]

    (event,) = stretch(10, chance=0.42)
    assert event == {"event": "ignored", "ms": 320, "mode": "normal", "mean": -40.0, "peak": -40.0, "clipped": 0.0,
                     "chance": 0.42, "bar": {"chance": 0.3, "level": -60.0}}
    for _ in range(40):  # a second later
        found.feed(loud, -80.0, 0.0, False, "normal")
    assert stretch(9) == []  # under 300 ms
    assert stretch(20, spoke_at_end=True) == []  # it became an utterance
    assert len(stretch(12)) == 1 and stretch(12) == []  # at most one a second
    hot = numpy.full(FRAME, 0.99, numpy.float32)
    for _ in range(40):
        found.feed(loud, -80.0, 0.0, False, "normal")
    for _ in range(10):
        found.feed(hot, 0.0, 0.1, False, "raised")
    assert found.feed(loud, -80.0, 0.0, False, "raised")["clipped"] == 1.0


# -- clipping -------------------------------------------------------------------------------------

def test_clipped_is_the_share_of_samples_at_or_above_half_a_db_below_full_scale():
    assert handsfree.clipped(struct.pack("<4h", 32767, -32768, 30934, 100)) == 0.75
    assert handsfree.clipped(b"") is None


def test_the_diagnostics_line_shows_clipping_the_bar_and_text():
    from nova.cli import diag_line, diag_summary
    rec = {"at": "2026-11-26T20:41:07", "mode": "raised", "phase": "speaking", "speech_ms": 640,
           "level_db": {"mean": -38.5, "peak": -20.0}, "clipped": 0.12, "outcome": "ignored:below-bar",
           "language": None, "no_speech_prob": None, "avg_logprob": None, "words": None,
           "wake": "none", "wake_at": "none", "near_wake": False, "vad_max": 0.31, "bar": {"chance": 0.8, "level": -30.0}}
    assert diag_line(rec) == ("20:41:07  raised  speaking  0.6s  -38/-20 dB  vad .31 bar .80/-30 dB  CLIP 12%"
                              "  → ignored:below-bar")
    said = {**rec, "clipped": 0.005, "vad_max": None, "bar": None, "outcome": "dropped:no-wake", "text": "hey noba"}
    assert diag_line(said).endswith('dB  → dropped:no-wake\n    "hey noba"')
    assert diag_line({**said, "text": "a" * 300, "text_cut": True}).endswith('"' + "a" * 300 + '…"')
    assert diag_line({**said, "text": "a" * 300, "text_cut": False}).endswith('"' + "a" * 300 + '"')
    assert "clipped" not in diag_summary([rec, rec, said])
    assert diag_summary([rec, rec, rec, said, {**said, "clipped": None}]).endswith(
        "\nclipped utterances: 3 of 4 — the microphone input is too loud; lower it in the system sound settings")


def test_voice_diag_with_text_warns_first_and_shows_what_was_heard(monkeypatch, capsys):
    import httpx

    from nova import cli
    posted, gets = [], []
    rec = {"at": "2026-11-26T20:41:07", "mode": "normal", "phase": "listening", "speech_ms": 1800,
           "level_db": {"mean": -27.2, "peak": -12.0}, "clipped": 0.0, "outcome": "dropped:no-wake",
           "language": "en", "no_speech_prob": 0.1, "avg_logprob": -0.3, "words": 2, "wake": "none",
           "wake_at": "none", "near_wake": True, "vad_max": None, "bar": None, "text": "hey noba"}

    def answer(request):
        if request.method == "POST":
            posted.append(json.loads(request.content))
            return httpx.Response(200, json={})
        gets.append(1)
        if len(gets) > 1:
            raise KeyboardInterrupt  # Ctrl-C switches off as before
        return httpx.Response(200, json={"enabled": True, "total": 1, "text": True, "records": [rec]})

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(time, "sleep", lambda s: None)
    assert cli._voice_diag("http://127.0.0.1:4700", 1, text=True) == 0
    assert posted == [{"enabled": True, "text": True}, {"enabled": False}]
    out = capsys.readouterr().out.splitlines()
    assert out[0] == ("With text: what the microphone hears in this room is shown here and kept in memory until "
                      "diagnostics stop — including other people. Nothing is saved.")
    assert out[2].endswith("→ dropped:no-wake") and out[3] == '    "hey noba"'
    posted.clear()
    gets.clear()
    assert cli._voice_diag("http://127.0.0.1:4700", 1) == 0 and posted[0] == {"enabled": True}
    assert "With text" not in capsys.readouterr().out


def test_the_record_keeps_the_language_whisper_was_told(room):
    r = room()
    r.hf.diag.switch(True)
    r.hf._rec = {"language": None}
    r.hf._figures("Hey Nova", {"text": "Hey Nova", "language": "en"})
    assert r.hf._rec["language"] == "en" and r.hf._rec["wake"] == "hey-nova" and "ours" not in r.hf._rec


@pytest.mark.parametrize("broken", ["levels", "wake_form", "add"])
async def test_a_bug_in_the_diagnostics_never_stops_listening(room, monkeypatch, broken):
    def boom(*args, **kwargs):
        raise RuntimeError("a bug")
    if broken == "add":
        monkeypatch.setattr(handsfree.Diag, "add", boom)
    else:
        monkeypatch.setattr(handsfree, broken, boom)
    r = room()
    r.hf.diag.switch(True)
    await r.start()
    r.say("add buy milk to my todo list")
    r.say("Hey NOVA, add buy milk to my todo list")
    await r.until(lambda: len(r.turns()) == 1)
    assert backlog_items(r.cfg) == [("buy milk", "Other")] and r.hf.status()["state"] == "listening"
    assert r.hf.diag.status()["enabled"] is False  # switched off by the bug


@pytest.mark.parametrize("minutes", ["nan", "inf", "-inf", "0.05", "31", "five"])
def test_voice_diag_minutes_must_be_a_finite_number_from_a_tenth_to_thirty(minutes, capsys):
    from nova.cli import main
    with pytest.raises(SystemExit) as stop:
        main(["voice-diag", "--minutes", minutes])
    assert stop.value.code == 2 and "--minutes" in capsys.readouterr().err


def test_voice_diag_switches_off_however_it_ends(monkeypatch, capsys):
    import httpx

    from nova import cli
    posted, gets = [], []

    def answer(request):
        if request.method == "POST":
            posted.append(json.loads(request.content)["enabled"])
            if len(posted) == 1:
                raise KeyboardInterrupt  # Ctrl-C while it is being switched on
            return httpx.Response(200, json={})
        gets.append(1)
        return httpx.Response(500)

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer)))
    assert cli._voice_diag("http://127.0.0.1:4700", 1) == 0 and posted == [True, False]
    posted.clear()

    def answer_on(request):
        if request.method == "POST":
            posted.append(json.loads(request.content)["enabled"])
            return httpx.Response(200, json={})
        return httpx.Response(500, json={"error": "boom"})

    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer_on)))
    assert cli._voice_diag("http://127.0.0.1:4700", 1) == 1 and posted == [True, False]
    out = capsys.readouterr().out
    assert "500" in out and "Traceback" not in out


def test_the_diagnostics_api(client, monkeypatch):
    with client() as c:
        assert c.get("/api/voice/handsfree/diag").json() == {"enabled": False, "since": None, "total": 0,
                                                             "text": False, "records": []}
        assert c.post("/api/voice/handsfree/diag", json={"enabled": "yes"}).status_code == 400
        on = c.post("/api/voice/handsfree/diag", json={"enabled": True}).json()
        assert on["enabled"] is True and on["since"] and on["records"] == []
        assert c.post("/api/voice/handsfree/diag", json={"enabled": True},
                      headers={"Origin": "https://evil.example"}).status_code == 403  # the same guard
        c.app.state.handsfree.diag.add({"outcome": "dropped:no-wake"})
        assert c.get("/api/voice/handsfree/diag").json()["total"] == 1
        off = c.post("/api/voice/handsfree/diag", json={"enabled": False}).json()
        assert off == {"enabled": False, "since": None, "total": 0, "text": False, "records": []}
        assert on["text"] is False
        for wrong in ({"enabled": False, "text": True}, {"enabled": True, "text": "yes"}):
            assert c.post("/api/voice/handsfree/diag", json=wrong).status_code == 400
        assert c.app.state.handsfree.diag.on() is False  # neither switched anything on
        with_text = c.post("/api/voice/handsfree/diag", json={"enabled": True, "text": True}).json()
        assert with_text["enabled"] is True and with_text["text"] is True
        assert c.get("/api/voice/handsfree/diag").json()["text"] is True
        assert c.post("/api/voice/handsfree/diag", json={"enabled": False}).json()["text"] is False


def test_the_diagnostics_line_and_summary():
    from nova.cli import diag_line, diag_summary
    rec = {"at": "2026-11-26T20:41:07", "mode": "normal", "phase": "listening", "speech_ms": 1800,
           "level_db": {"mean": -27.2, "peak": -12.0}, "outcome": "sentence", "language": "en",
           "no_speech_prob": 0.11, "avg_logprob": -0.44, "words": 3, "wake": "noah", "wake_at": "start",
           "near_wake": False}
    assert diag_line(rec) == ("20:41:07  normal  listening  1.8s  -27/-12 dB  en  ns .11 lp -.44  3w  "
                              "wake=noah@start  → sentence")
    short = {**rec, "outcome": "dropped:short", "speech_ms": 180, "level_db": {"mean": None, "peak": None},
             "language": None, "no_speech_prob": None, "avg_logprob": None, "words": None,
             "wake": "none", "wake_at": "none"}
    assert diag_line(short) == "20:41:07  normal  listening  0.2s  → dropped:short"
    missed = {**rec, "outcome": "dropped:no-wake", "wake": "none", "wake_at": "none", "near_wake": True,
              "level_db": {"mean": -41.0, "peak": -30.0}}
    assert diag_line(missed).endswith("3w  near-wake  → dropped:no-wake")
    assert diag_summary([rec, short, missed, missed]) == (
        "outcomes: dropped:no-wake 2, sentence 1, dropped:short 1\n"
        "wake forms: none 3, noah 1; near misses: 2\n"
        "median level: woke -27.2 dB (1), dropped as no-wake -41.0 dB (2)")
