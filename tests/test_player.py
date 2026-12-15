"""The player (hands-free phase 2): sorting "play" and its controls, the search, mpv over its socket, the API.

mpv and yt-dlp are stand-ins (fake_mpv.py, fake_ytdlp.py); nothing here reaches YouTube.
"""

import asyncio
import json
import os
import shutil
import signal
import socket
import sys
import stat
import tempfile
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nova import commands, player as playing
from nova.api import create_app
from nova.config import Config, load_config
from nova.net import REASONS, Outbound
from nova.player import NOTHING, Player
from nova.preflight import honest_list, player_check

from test_api import ApiShelf, parse_sse
from test_chat import FakeBrain, FakeShelf, make_deps, names, payload
from test_commands import FakeJev, conversation_of, jev_says, local_says, said, turn
from test_remote import app, lan, remote_cfg, sign_in  # noqa: F401  (fixtures)

HERE = Path(__file__).parent
MPV = [sys.executable, str(HERE / "fake_mpv.py")]
YTDLP = [sys.executable, str(HERE / "fake_ytdlp.py")]
A1, B2, C3 = (f"https://www.youtube.com/watch?v={i}" for i in ("aaaaaaaaaa1", "bbbbbbbbbb2", "cccccccccc3"))


def ytdlp(**fake):
    """The stand-in yt-dlp told how to behave (see fake_ytdlp.py)."""
    return [*YTDLP, "--fake", json.dumps(fake)]


def found(*entries):
    """A search answer with these (title, video id) results."""
    return ytdlp(out=json.dumps({"entries": [
        {"title": title, "url": f"https://www.youtube.com/watch?v={video}"} for title, video in entries]}))


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(playing, "SETTLE_S", 0.02)  # the stand-in gives up at once or not at all


@pytest.fixture
def pcfg(corpus_cfg):
    short = Path(tempfile.mkdtemp(prefix="nova-p-"))  # a unix socket's path may be 107 bytes at most
    yield replace(corpus_cfg, data_dir=short)
    shutil.rmtree(short, ignore_errors=True)


def no_display(**more) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "DISPLAY", "XDG_RUNTIME_DIR")}
    return {**env, **more}


def make(cfg, **over) -> Player:
    return Player(cfg, **{"outbound": Outbound(), "mpv": MPV, "ytdlp": YTDLP, "env": no_display(), **over})


@pytest.fixture
async def player(pcfg):
    p = make(pcfg)
    yield p
    await p.close()


async def fake(p, name):
    """What the stand-in mpv holds: a property, or what it was started with and told to load."""
    return (await p._ipc(["get_property", name]))[0]


async def until(check, seconds=5.0):
    end = time.monotonic() + seconds
    while not await check():
        assert time.monotonic() < end, "waited too long"
        await asyncio.sleep(0.02)


async def loading(p, title="A slow one"):
    """mpv was told to load it and has not said that it did."""
    now = await p.status()
    return now["state"] == "loading" and now["title"] == title and p._alive() and await p._accepts() \
        and bool(await fake(p, "fake-loaded"))


async def psort(sentence, jev=None, brain=None, playing=False):
    return await commands.understand(sentence, set(), jev, FakeShelf(brain) if brain else None, playing)


# -- A. sorting: fixed phrases ------------------------------------------------------------

def play(words, video=False):
    return {"action": "play", "words": words, "video": video}


@pytest.mark.parametrize("sentence,fields", [
    ("play some music", play("some music")),
    ("play the song Killing in the Name", play("the song Killing in the Name")),
    ("play the album Nevermind", play("the album Nevermind")),
    ("play me some music", play("me some music")),
    ("Hey NOVA, play some quiet piano music.", play("some quiet piano music")),
    ("play Clocks on youtube", play("Clocks")),
    ("play lofi radio", play("lofi radio")),
    ("play the Interstellar soundtrack", play("the Interstellar soundtrack")),
    ("play despacito on YouTube", play("despacito")),
    ("play the video big buck bunny trailer", play("big buck bunny trailer", True)),
    ("play music one two three four five six seven eight nine", play("music one two three four five six seven eight nine")),
    ("play the video of the Apollo 11 landing", play("the Apollo 11 landing", True)),
    ("play a video with cats", play("cats", True)),
    ("watch the video of the Artemis launch", play("the Artemis launch", True)),
    ("watch a video about owls", play("about owls", True)),
    ("watch the Artemis launch on YouTube", play("the Artemis launch", True)),
    ("zagraj muzykę Dawid Podsiadło", play("Dawid Podsiadło")),
    ("puść coś spokojnego", play("coś spokojnego")),
    ("pusc cos spokojnego", play("cos spokojnego")),
    ("zagraj trochę jazzu", play("trochę jazzu")),
    ("puść jakąś piosenkę o lecie", play("jakąś piosenkę o lecie")),
    ("włącz jakiś spokojny jazz", play("jakiś spokojny jazz")),
    ("odtwórz album Kind of Blue", play("Kind of Blue")),
    ("puść kawałek Dżem Whisky", play("Dżem Whisky")),
    ("włącz muzykę do pracy", play("do pracy")),
    ("wlacz muzyke do pracy", play("do pracy")),
    ("zagraj utwór Time", play("Time")),
    ("obejrzyj film o kotach", play("o kotach", True)),
    ("włącz film o kotach", play("o kotach", True)),
    ("włącz wideo z lądowania", play("z lądowania", True)),
    # controls that name what they act on, and the volume: fixed whether or not something plays
    ("pause the music", {"action": "pause"}), ("zapauzuj muzykę", {"action": "pause"}),
    ("wstrzymaj muzykę", {"action": "pause"}),
    ("resume the music", {"action": "resume"}), ("continue playing", {"action": "resume"}),
    ("wznów muzykę", {"action": "resume"}),
    ("stop the music", {"action": "stop"}), ("stop playing", {"action": "stop"}),
    ("nova, stop the video", {"action": "stop"}), ("zatrzymaj muzykę", {"action": "stop"}),
    ("zatrzymaj muzyke", {"action": "stop"}), ("wyłącz muzykę", {"action": "stop"}),
    ("next song", {"action": "next"}), ("skip this track", {"action": "next"}),
    ("nastepna piosenka", {"action": "next"}), ("następny utwór", {"action": "next"}),
    ("previous track", {"action": "previous"}), ("poprzednia piosenka", {"action": "previous"}),
    ("volume up", {"action": "louder"}), ("volume down", {"action": "quieter"}),
    ("volume 40", {"action": "volume", "value": 40}), ("set the volume to 15%", {"action": "volume", "value": 15}),
    ("głośność 40", {"action": "volume", "value": 40}), ("ustaw glosnosc na 25", {"action": "volume", "value": 25}),
    ("volume 140", {"action": "volume", "value": 140}),  # the player answers that it goes to 100
    ("what is playing", {"action": "status"}), ("what's playing?", {"action": "status"}),
    ("co gra", {"action": "status"}), ("co teraz gra?", {"action": "status"}),
])
@pytest.mark.parametrize("playing", [False, True])
async def test_fixed_phrases_for_the_player_are_final_and_make_no_call(sentence, fields, playing):
    jev, brain = FakeJev(jev_says(sentence, "question")), FakeBrain()
    command = await psort(sentence, jev, brain, playing)
    assert (command.kind, command.fields, command.sorted_by) == ("play", fields, "fixed")
    assert jev.calls == [] and brain.calls == []


BARE = [
    ("pause", "pause"), ("Pause.", "pause"), ("pause it", "pause"), ("pauza", "pause"), ("zapauzuj", "pause"),
    ("wstrzymaj", "pause"), ("play", "resume"), ("resume", "resume"), ("unpause", "resume"), ("wznów", "resume"),
    ("graj dalej", "resume"), ("next", "next"), ("next one", "next"), ("skip", "next"), ("skip it", "next"),
    ("następny", "next"), ("nastepna", "next"), ("previous", "previous"), ("poprzedni", "previous"),
    ("poprzednia", "previous"), ("louder", "louder"), ("turn it up", "louder"), ("głośniej", "louder"),
    ("glosniej", "louder"), ("quieter", "quieter"), ("turn it down", "quieter"), ("ciszej", "quieter"),
]


@pytest.mark.parametrize("sentence,action", BARE)
async def test_a_bare_control_is_the_players_only_while_something_plays(sentence, action):
    command = await psort(sentence, playing=True)
    assert (command.kind, command.fields, command.sorted_by) == ("play", {"action": action}, "fixed")
    assert commands.fixed(sentence, set(), False) is None  # idle: an ordinary word again
    jev = FakeJev(jev_says(sentence, "question"))
    assert (await psort(sentence, jev, FakeBrain(), playing=False)).kind == "question" and len(jev.calls) == 1


@pytest.mark.parametrize("sentence", [
    "stop", "how do I play chess?", "the next meeting is on Friday", "pause for thought", "watch",
    "what is playing at the cinema", "next week I am away", "volume of a sphere", "louder than bombs is a film",
    "zatrzymaj się", "co gra w kinie", "continue", "kontynuuj",  # what people type to make an answer go on
    # "play" without a media cue is everyday English or a title only a sorter can tell: never fixed
    "play it safe", "play that back to me", "play this by ear", "play it by ear", "play again",
    "play along with me", "play with the settings a bit", "play out the scenario", "play around with the config",
    "play devil's advocate on this plan", "play devil’s advocate", "play games with me", "play role of a lawyer",
    "play dead", "play fair", "play nice with the others", "play the guitar for me",
    "play chess with me tonight please", "play by the rules", "play ball", "play video games",
    "play a video game with me", "play the drums", "play dumb", "play for time", "play a trick on him",
    "play back the last message", "play It's My Life", "play With or Without You", "play Hans Zimmer",
    "play some Hans Zimmer", "play rage against the machine", "play Clocks by Coldplay", "play stand by me",
    "play Time by Hans Zimmer", "play chess by mail", "play football by the river", "play the game by the rules",
    "play cards by the fire", "play track and field", "play the music teacher a trick", "play the album art game",
    "play song by song analysis", "play a trick on the new radio host",
    # a question, more than ten words
    "play piano like a pro?", "play some music?", "play the song one two three four five six seven eight nine ten",
    # A2: a bare "watch …"
    "watch the Artemis launch", "watch out for the dog", "watch this space", "watch out on youtube?",
    # A3: Polish verbs without a media noun
    "zagraj ze mną w szachy", "puść mnie", "zagraj Dawid Podsiadło", "włącz światło w kuchni", "odtwórz to",
    "obejrzyj lądowanie na Księżycu", "włącz muzykę", "puść muzykę a b c d e f g h i j k",
])
@pytest.mark.parametrize("playing", [False, True])
async def test_other_wording_is_not_a_player_phrase(sentence, playing):
    assert commands.fixed(sentence, set(), playing) is None


@pytest.mark.parametrize("sentence", ["play some music", "pause the music", "volume 40", "co gra", "next"])
async def test_without_a_player_nothing_is_its_phrase(corpus_cfg, sentence):
    assert commands.fixed(sentence, set()) is None and commands.fixed(sentence, set(), None) is None
    brain = FakeBrain()
    evts = await turn(make_deps(corpus_cfg, brain), sentence)  # exactly as before there was a player
    assert payload(evts, "route")["route"] in ("chat", "smalltalk") and said(evts) == "An answer."


@pytest.mark.parametrize("sentence", ["next", "play", "pause", "skip it", "louder", "poprzedni"])
async def test_a_bare_control_with_nothing_playing_is_ordinary_chat(corpus_cfg, player, sentence):
    brain = FakeBrain()
    evts = await turn(replace(make_deps(corpus_cfg, brain), player=player), sentence)
    assert payload(evts, "route")["route"] in ("chat", "smalltalk") and said(evts) == "An answer."
    assert len(brain.calls) == 1 and player._proc is None


async def test_a_bare_control_works_while_playing_or_paused(corpus_cfg, player):
    deps = replace(make_deps(corpus_cfg, FakeBrain()), player=player)
    await player.play("jazz")
    assert said(await turn(deps, "pause")) == "Paused."
    assert said(await turn(deps, "next")) == "Playing: jazz (second)."
    assert said(await turn(deps, "pause")) == "Paused." and said(await turn(deps, "play")) == "Playing: jazz (second)."


@pytest.mark.parametrize("text", ["stop", "Stop!", "nova, stop", "STOP."])
async def test_a_bare_stop_is_never_the_players(corpus_cfg, player, text):
    jev, brain = FakeJev(jev_says(text, "play", media="stop")), FakeBrain()
    assert (await psort(text, jev, brain, playing=True)).kind == "question"
    assert jev.calls == [] and brain.calls == []  # not even asked: nobody can sort it into a stop
    deps = replace(make_deps(corpus_cfg, brain), jev=jev, player=player)
    await player.play("rain sounds")
    evts = await turn(deps, text)
    assert payload(evts, "route")["route"] in ("chat", "smalltalk") and "receipt" not in names(evts)
    assert (await player.status())["state"] == "playing"


# -- sorting: Jev, then the local model -----------------------------------------------------

@pytest.mark.parametrize("sentence,says,fields", [
    ("I would love to hear Hans Zimmer now", dict(text="Hans Zimmer", media="play"), play("Hans Zimmer")),
    ("put the Apollo 11 landing on the screen", dict(text="Apollo 11 landing", media="play", video=True),
     play("Apollo 11 landing", True)),
    ("make it a bit quieter please", dict(media="quieter"), {"action": "quieter"}),
    ("that is enough music for today", dict(media="stop"), {"action": "stop"}),
    ("which song is on right now", dict(media="status"), {"action": "status"}),
    ("put the volume at 40 please", dict(media="volume"), {"action": "volume", "value": 40}),
])
async def test_jev_sorts_play_and_its_controls(sentence, says, fields):
    jev, brain = FakeJev(jev_says(sentence, "play", **says)), FakeBrain()
    command = await psort(sentence, jev, brain)
    assert (command.kind, command.fields, command.sorted_by, command.note) == ("play", fields, "jev", "")
    state, questions = jev.calls[0]
    assert set(state) == {"sentence", "words"} and state["sentence"] == sentence  # the sentence only
    assert list(questions["media"]["criteria"]) == [*commands.MEDIA, "none"] and questions["video"]["type"] == "noul"
    assert brain.calls == []


@pytest.mark.parametrize("sentence,says", [
    ("turn the volume to something nice", dict(media="volume")),      # no number: code never invents one
    ("set the volume between 20 and 30", dict(media="volume")),       # two numbers
    ("music is the food of love", dict(media="none")),
    ("sing me a song yourself", dict(media="sing")),                   # not in the closed list
])
async def test_a_play_jev_cannot_fill_in_is_a_question(sentence, says):
    assert (await psort(sentence, FakeJev(jev_says(sentence, "play", **says)), FakeBrain())).kind == "question"


@pytest.mark.parametrize("sentence,found_,fields", [
    ("I would love to hear Hans Zimmer now", dict(text="Hans Zimmer", media="play", video=False), play("Hans Zimmer")),
    ("put the Apollo 11 landing on the screen", dict(text="Apollo 11 landing", media="play", video=True),
     play("Apollo 11 landing", True)),
    ("make it a bit quieter please", dict(text="", media="quieter"), {"action": "quieter"}),
    ("put the volume at 40 please", dict(text="", media="volume"), {"action": "volume", "value": 40}),
])
async def test_the_local_model_sorts_play_and_its_controls(sentence, found_, fields):
    brain = local_says(kind="play", when="", change="", **found_)
    command = await psort(sentence, FakeJev(None), brain)
    assert (command.kind, command.fields, command.sorted_by) == ("play", fields, "local")
    assert command.note == commands.JEV_SILENT
    assert '"media"' in brain.calls[0][0][0]["content"] and "louder" in brain.calls[0][0][0]["content"]


@pytest.mark.parametrize("found_", [
    dict(text="Hans Zimmer", media=""), dict(text="", media="play"), dict(text="Mozart", media="play"),
])
async def test_a_local_play_that_cannot_be_used_is_a_question(found_):
    brain = local_says(kind="play", when="", change="", **found_)
    assert (await psort("I would love to hear Hans Zimmer now", FakeJev(None), brain)).kind == "question"


# -- B. what the local model sorted never plays at once ----------------------------------------

HEAR = "I would love to hear Hans Zimmer now"


def local_deps(corpus_cfg, player, **found_):
    brain = local_says(kind="play", when="", change="", **found_)
    return replace(make_deps(corpus_cfg, brain), jev=FakeJev(None), player=player), brain


async def test_a_play_the_local_model_sorted_is_read_back_and_plays_after_a_yes(corpus_cfg, player):
    deps, _ = local_deps(corpus_cfg, player, text="Hans Zimmer", media="play", video=False)
    evts = await turn(deps, HEAR)
    assert said(evts) == f"Play Hans Zimmer. {commands.JEV_SILENT} Go ahead?"
    assert payload(evts, "confirm")["kind"] == "play" and "receipt" not in names(evts)
    assert player._proc is None and (await player.status())["state"] == "idle"  # nothing searched or started
    evts = await turn(deps, "yes", conversation_of(evts))
    assert said(evts) == f"Playing: Hans Zimmer (first). {commands.JEV_SILENT}"
    assert payload(evts, "receipt")["action"] == "play" and (await player.status())["state"] == "playing"


async def test_a_no_to_a_local_play_plays_nothing(corpus_cfg, player):
    deps, _ = local_deps(corpus_cfg, player, text="Apollo 11", media="play", video=True)
    evts = await turn(deps, "put Apollo 11 on the screen")
    assert said(evts) == f"Play the video Apollo 11. {commands.JEV_SILENT} Go ahead?"
    assert said(await turn(deps, "no", conversation_of(evts))) == "Cancelled. Nothing was done."
    assert player._proc is None


async def test_a_control_the_local_model_sorted_counts_only_while_something_plays(corpus_cfg, player):
    deps, brain = local_deps(corpus_cfg, player, text="", media="quieter")
    evts = await turn(deps, "make it a bit softer please")
    assert payload(evts, "route")["route"] in ("chat", "smalltalk") and said(evts) == "An answer."  # a question
    assert len(brain.calls) == 2 and deps.pending == {}
    await player.play("jazz")
    deps, _ = local_deps(corpus_cfg, player, text="", media="quieter")
    assert said(await turn(deps, "make it a bit softer please")) == f"Volume 60. {commands.JEV_SILENT}"


@pytest.mark.parametrize("sentence,media", [("skip it for now", "next"), ("a bit louder please", "louder"),
                                            ("carry on then", "resume"), ("hold on a second", "pause")])
async def test_a_bare_control_jev_sorted_with_nothing_playing_is_a_question(corpus_cfg, player, sentence, media):
    jev, brain = FakeJev(jev_says(sentence, "play", media=media)), FakeBrain()
    deps = replace(make_deps(corpus_cfg, brain), jev=jev, player=player)
    evts = await turn(deps, sentence)
    assert payload(evts, "route")["route"] in ("chat", "smalltalk") and said(evts) == "An answer."
    await player.play("jazz")
    assert payload(await turn(deps, sentence), "route")["route"] == "play"  # in use: Jev is taken at its word


@pytest.mark.parametrize("sentence,media,answer", [
    ("that is enough music for today", "stop", NOTHING), ("which song is on right now", "status", NOTHING),
    ("put the volume at 40 please", "volume", "Volume set to 40 for the next play."),
    ("wycisz trochę tę muzykę", "quieter", NOTHING),
])
async def test_a_control_jev_sorted_that_names_the_player_answers_plainly(corpus_cfg, player, sentence, media, answer):
    deps = replace(make_deps(corpus_cfg, FakeBrain()), jev=FakeJev(jev_says(sentence, "play", media=media)), player=player)
    assert said(await turn(deps, sentence)) == answer


# -- the search --------------------------------------------------------------------------

@pytest.mark.parametrize("words", [
    "--exec rm -rf ~", "-o /etc/passwd", "x; rm -rf ~ && $(reboot) `id` | tee > /dev/null", "a 'quoted\" one",
    "https://evil.example/x.mp4", "/etc/passwd",
])
async def test_search_words_reach_yt_dlp_as_one_argument_that_is_never_an_option(pcfg, tmp_path, words):
    p = make(pcfg, ytdlp=ytdlp(seen=str(tmp_path / "seen.json")))
    try:
        did = await p.play(words)
        args = json.loads((tmp_path / "seen.json").read_text())["argv"]
        assert args[-2:] == ["--", f"ytsearch5:{words}"] and args.count(args[-1]) == 1
        assert did.answer == f"Playing: {words} (first)."
        assert await fake(p, "fake-loaded") == [A1]  # only a YouTube address from the result, never the words
    finally:
        await p.close()


async def test_search_words_are_capped_before_they_reach_yt_dlp(tmp_path):  # D18
    await playing.search(ytdlp(seen=str(tmp_path / "seen.json")), "ab " * 300)
    query = json.loads((tmp_path / "seen.json").read_text())["argv"][-1]
    assert query == "ytsearch5:" + ("ab " * 300)[:200] and len(query) == 210


@pytest.mark.parametrize("url,kept", [  # D17
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL123&t=5", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
    ("https://www.youtube.com/shorts/abc_DEF-123", "https://www.youtube.com/watch?v=abc_DEF-123"),
    ("https://www.youtube.com/playlist?list=PL1234567890", None),
    ("https://www.youtube.com/channel/UC1234567890", None), ("https://www.youtube.com/@someone", None),
    ("https://www.youtube.com/watch", None), ("https://www.youtube.com/watch?v=", None),
    ("https://www.youtube.com/watch?v=a b", None), ("https://www.youtube.com/watch?v=--opt=x;y", None),
    ("https://www.youtube.com/shorts/abc/def", None), ("https://www.youtube.com/watchx?v=dQw4w9WgXcQ", None),
    ("http://www.youtube.com/watch?v=dQw4w9WgXcQ", None), ("https://youtube.com/watch?v=dQw4w9WgXcQ", None),
    ("https://www.youtube.com.evil.example/watch?v=dQw4w9WgXcQ", None),
    ("https://www.youtube.com@evil.example/watch?v=dQw4w9WgXcQ", None),
    ("https://example.com/watch?v=dQw4w9WgXcQ", None), ("/etc/passwd", None), ("file:///etc/passwd", None),
    (None, None), (5, None),
])
def test_only_one_youtube_video_is_ever_an_address_for_mpv(url, kept):
    assert playing.video_url(url) == kept


async def test_titles_from_the_search_are_one_printable_line_of_200_characters():  # D16
    out = json.dumps({"entries": [
        {"title": "a\x00b\x1b[31m red\nline‮ two​" + "x" * 400, "url": A1},
        {"title": "\x07\n ", "url": B2}, {"title": None, "url": C3}]})
    results = await playing.search(ytdlp(out=out), "x")
    assert len(results) == 1 and results[0]["url"] == A1
    assert results[0]["title"] == ("a b [31m red line two " + "x" * 400)[:200] and len(results[0]["title"]) == 200


async def test_the_answer_carries_the_title_as_it_is_with_nothing_added(corpus_cfg, pcfg):
    # the chat shows the answer as plain text and the voice reads it: no escaping, no backslashes
    title = "Chopin: Nocturne op.9 No.2 - relax/study [HD] (1 hour) *live* a_b"
    p = make(pcfg, ytdlp=found((title + "\n", "aaaaaaaaaa1")))
    try:
        deps = replace(make_deps(corpus_cfg, FakeBrain()), player=p)
        evts = await turn(deps, "play some odd music")
        assert said(evts) == f"Playing: {title}." and "\\" not in said(evts)
        assert payload(evts, "receipt")["title"] == title and (await p.status())["title"] == title
        assert said(await turn(deps, "what is playing")) == f"Playing: {title}."
    finally:
        await p.close()


async def test_the_top_result_plays_and_the_answer_carries_its_title(player):
    did = await player.play("hans   zimmer\n time")
    assert (did.answer, did.status, did.changed) == ("Playing: hans zimmer time (first).", "ok", True)
    assert await fake(player, "fake-loaded") == [A1] and await fake(player, "options/vid") == "no"
    assert await player.status() == {"state": "playing", "title": "hans zimmer time (first)", "volume": 70,
                                     "video": False, "position": 12.5}
    argv = await fake(player, "fake-argv")
    assert "--idle=yes" in argv and "--vid=no" in argv and "--volume=70" in argv
    assert f"--input-ipc-server={player.cfg.player_dir / 'mpv.sock'}" in argv
    assert os.getsid(player._proc.pid) == player._proc.pid  # its own session
    noted = player.outbound.connections()
    assert noted and all(c == {"host": "www.youtube.com", "reason": "player.youtube", "loopback": False} for c in noted)


async def test_next_and_previous_move_through_the_results_and_skip_what_is_not_one_video(player):
    await player.play("jazz")
    assert (await player.control("previous")).answer == "That was the first result for jazz."
    assert (await player.control("next")).answer == "Playing: jazz (second)."
    assert (await player.control("next")).answer == "Playing: jazz (third)."
    last = await player.control("next")
    assert (last.answer, last.changed) == ("That was the last result for jazz.", False)
    assert (await player.control("previous")).answer == "Playing: jazz (second)."
    # another site and a playlist were in the answer and never played; the addresses are rebuilt from the id
    assert await fake(player, "fake-loaded") == [A1, B2, C3, B2]


async def test_a_new_play_replaces_what_is_playing(player):
    await player.play("first thing")
    pid = player._proc.pid
    await player.control("pause")
    did = await player.play("second thing")  # mpv ends the first file: that is not the new one failing
    assert did.answer == "Playing: second thing (first)." and player._proc.pid == pid  # one mpv, not two
    assert (await player.status())["state"] == "playing"  # a paused player does not swallow the new one
    assert (await player.control("next")).answer == "Playing: second thing (second)."


@pytest.mark.parametrize("out", ['{"entries": []}', '{"entries": null}',
                                 '{"entries": [{"title": "x", "url": "https://example.com/v"}, {"url": "' + A1 + '"}]}'])
async def test_nothing_found_says_so_and_starts_nothing(pcfg, out):
    p = make(pcfg, ytdlp=ytdlp(out=out))
    did = await p.play("zxqv")
    assert (did.answer, did.status, did.changed) == ("Nothing found for zxqv.", "ok", False)
    assert p._proc is None and (await p.status())["state"] == "idle"


async def test_nothing_found_leaves_what_is_playing_alone(player):
    await player.play("jazz")
    player._ytdlp = ytdlp(out='{"entries": []}')
    assert (await player.play("zxqv")).answer == "Nothing found for zxqv."
    assert (await player.control("status")).answer == "Playing: jazz (first)."
    assert (await player.control("next")).answer == "Playing: jazz (second)."


async def test_a_missing_yt_dlp_is_said_with_the_install_command(pcfg):
    p = make(pcfg, ytdlp=[str(pcfg.data_dir / "no-such-yt-dlp")])
    did = await p.play("jazz")
    assert (did.answer, did.status) == ("Could not play: yt-dlp is not installed (uv tool install yt-dlp).", "error")
    assert p._proc is None and not did.changed


@pytest.mark.parametrize("how,words", [
    (dict(exit=1), "the search failed (yt-dlp exited with 1; try uv tool upgrade yt-dlp)"),
    (dict(out="ERROR: Sign in to confirm"), "the search answer could not be read (try uv tool upgrade yt-dlp)"),
    (dict(out="[1, 2]"), "the search answer could not be read (try uv tool upgrade yt-dlp)"),
])
async def test_a_failed_search_is_said_plainly(pcfg, how, words):
    p = make(pcfg, ytdlp=ytdlp(**how))
    did = await p.play("jazz")
    assert (did.answer, did.status, did.changed) == (f"Could not play: {words}.", "error", False)
    assert p._proc is None


async def test_a_search_that_hangs_is_ended():
    with pytest.raises(playing.PlayerError, match="took more than 0.3 s"):
        await playing.search(ytdlp(sleep=30), "jazz", timeout=0.3)


# -- mpv -------------------------------------------------------------------------------------

async def test_a_missing_mpv_is_said_with_the_install_command(pcfg):
    p = make(pcfg, mpv=[str(pcfg.data_dir / "no-such-mpv")])
    did = await p.play("jazz")
    assert (did.answer, did.status) == (f"Could not play: mpv is not installed ({playing.INSTALL['mpv']}).", "error")
    assert (await p.status())["state"] == "idle" and (await p.control("pause")).answer == NOTHING


async def test_an_mpv_that_exits_as_it_starts_is_not_playing(pcfg):
    p = make(pcfg, mpv=[*MPV, "--fake", '{"exit": 1}'])
    did = await p.play("jazz")
    assert did.answer.startswith("Could not play: mpv did not start") and did.status == "error"
    assert p._proc is None and (await p.status())["state"] == "idle"


async def test_playing_is_said_only_when_mpv_loaded_the_file(pcfg):
    p = make(pcfg, ytdlp=found(("A broken one", "broken00001")))
    try:
        did = await p.play("jazz")
        assert (did.answer, did.status, did.changed) == ("Could not play: mpv could not open it (loading failed).",
                                                         "error", False)
        assert (await p.status())["state"] == "idle" and (await p.control("resume")).answer == NOTHING
        assert p._proc is None  # 2: after "Could not play" no mpv is left that could still start it
    finally:
        await p.close()


async def test_words_are_cleaned_where_an_answer_repeats_them(pcfg):  # 4
    p = make(pcfg, ytdlp=ytdlp(out='{"entries": []}'))
    assert (await p.play("zx\x1b[31mqv\n\u202e  two")).answer == "Nothing found for zx [31mqv two."
    p._ytdlp = YTDLP
    try:
        await p.play("ja\x07zz\tnow")
        assert (await p.control("previous")).answer == "That was the first result for ja zz now."
    finally:
        await p.close()


async def test_words_the_search_cannot_take_are_an_ordinary_error(pcfg):  # 3
    did = await make(pcfg).play("ja\x00zz")
    assert (did.answer, did.status) == ("Could not play: those search words cannot be used.", "error")


async def test_a_file_that_ends_before_it_loaded_fails_at_once(pcfg):  # C11
    p = make(pcfg, ytdlp=found(("Gone in a blink", "ended000001")))
    try:
        await p.play("x")  # mpv is up: the time below is the load alone
        started = time.monotonic()
        did = await p.play("x")
        assert (did.answer, did.status) == ("Could not play: mpv could not open it (it ended at once: eof).", "error")
        assert time.monotonic() - started < 5 and (await p.status())["state"] == "idle"
    finally:
        await p.close()


async def test_a_stream_that_never_starts_is_given_up_and_stopped(pcfg, monkeypatch):
    monkeypatch.setattr(playing, "LOAD_TIMEOUT_S", 0.3)
    p = make(pcfg, ytdlp=found(("A slow one", "slow0000001")))
    try:
        did = await p.play("jazz")
        assert (did.answer, did.status) == ("Could not play: mpv did not start it within 0.3 s.", "error")
        assert p._proc is None and (await p.status())["state"] == "idle"  # ended: it can never start later
    finally:
        await p.close()


# C5, C6, C10: a load in flight

@pytest.fixture
async def slow(pcfg):
    p = make(pcfg, ytdlp=found(("A slow one", "slow0000001")))
    yield p
    await p.close()


async def test_the_status_says_loading_and_never_waits_for_the_load(slow):
    task = asyncio.create_task(slow.play("jazz"))
    await asyncio.sleep(0)
    assert await slow.status() == {"state": "loading", "title": "jazz", "volume": 70, "video": False,
                                   "position": None}  # still searching: the words so far
    await until(lambda: loading(slow))
    started = time.monotonic()
    assert await slow.status() == {"state": "loading", "title": "A slow one", "volume": 70, "video": False,
                                   "position": None}
    did = await slow.control("status")  # "what is playing" does not wait for the load either
    assert (did.answer, did.changed) == ("Loading: A slow one.", False)
    assert time.monotonic() - started < 0.5 and not task.done()
    task.cancel()


async def test_stop_during_a_load_cancels_it_and_nothing_is_left_playing(slow):
    task = asyncio.create_task(slow.play("jazz"))
    await until(lambda: loading(slow))
    proc, started = slow._proc, time.monotonic()
    did = await slow.control("stop")
    assert (did.answer, did.changed) == ("Stopped.", True) and time.monotonic() - started < 2
    assert (await task).answer == "Stopped before it started."
    assert proc.returncode is not None and slow._proc is None and await slow.status() == IDLE
    assert (await slow.control("next")).answer == NOTHING  # a stop forgets the results


async def test_stop_during_a_search_ends_it_and_nothing_starts(pcfg):
    p = make(pcfg, ytdlp=ytdlp(sleep=30))
    task = asyncio.create_task(p.play("jazz"))
    await asyncio.sleep(0.3)
    started = time.monotonic()
    assert (await p.control("stop")).answer == "Stopped."
    assert (await task).answer == "Stopped before it started." and time.monotonic() - started < 2
    assert p._proc is None and await p.status() == IDLE


async def test_a_search_does_not_hold_up_the_status_or_a_control(player):
    await player.play("jazz")
    player._ytdlp = ytdlp(sleep=1.5)
    task = asyncio.create_task(player.play("blues"))
    await asyncio.sleep(0.2)
    started = time.monotonic()
    assert ((await player.status())["state"], (await player.status())["title"]) == ("loading", "blues")
    assert (await player.control("pause")).answer == "Paused." and await fake(player, "pause") is True
    assert time.monotonic() - started < 0.5 and not task.done()
    assert (await task).answer == "Playing: blues (first)." and (await player.status())["state"] == "playing"


async def test_a_play_dropped_while_it_loads_leaves_nothing_playing(slow):
    task = asyncio.create_task(slow.play("jazz"))
    await until(lambda: loading(slow))
    proc = slow._proc
    task.cancel()  # the request went away between loadfile and file-loaded
    with pytest.raises(asyncio.CancelledError):
        await task
    assert proc.returncode is not None and slow._proc is None and slow._starting == set()
    assert await slow.status() == IDLE and (await slow.control("pause")).answer == NOTHING


async def test_of_two_quick_plays_the_later_one_plays(player):
    player._ytdlp = ytdlp(sleep=0.6)
    first = asyncio.create_task(player.play("first thing"))
    await asyncio.sleep(0.1)
    second = asyncio.create_task(player.play("second thing"))
    await asyncio.sleep(0.1)
    assert (await player.status())["title"] == "second thing"  # the latest request's
    assert (await first).answer == "Not played: a newer play took its place."
    assert (await second).answer == "Playing: second thing (first)."
    assert await fake(player, "fake-loaded") == [A1] and (await player.status())["title"] == "second thing (first)"
    assert player._pending == {} and player._starting == set() and player._replaced == set()


async def test_a_newer_play_takes_the_place_of_one_that_is_loading(pcfg):
    p = make(pcfg, ytdlp=found(("A slow one", "slow0000001")))
    try:
        first = asyncio.create_task(p.play("jazz"))
        await until(lambda: loading(p))
        p._ytdlp = YTDLP
        second = asyncio.create_task(p.play("blues"))
        await asyncio.sleep(0.05)
        started = time.monotonic()
        assert (await p.status())["title"] in ("blues", "blues (first)")  # never behind the first load
        assert time.monotonic() - started < 0.3
        assert (await first).answer == "Not played: a newer play took its place."
        assert (await second).answer == "Playing: blues (first)." and (await p.status())["state"] == "playing"
    finally:
        await p.close()


async def test_two_quick_presses_of_next_move_two_steps(player):
    await player.play("jazz")
    one, two = await asyncio.gather(player.control("next"), player.control("next"))
    assert (one.answer, two.answer) == ("Playing: jazz (second).", "Playing: jazz (third).")
    assert (await player.status())["title"] == "jazz (third)" and await fake(player, "fake-loaded") == [A1, B2, C3]
    one, two = await asyncio.gather(player.control("previous"), player.control("previous"))
    assert (one.answer, two.answer) == ("Playing: jazz (second).", "Playing: jazz (first).")


# 4: "Playing" only for what mpv still plays a moment after it loaded

@pytest.mark.parametrize("video,why", [("noaudio0001", "audio output initialization failed"),
                                       ("dies0000001", "no audio output?")])
async def test_an_mpv_that_gives_up_right_after_loading_is_not_playing(pcfg, video, why):
    p = make(pcfg, ytdlp=found(("No sound here", video)))
    try:
        did = await p.play("jazz")
        assert (did.answer, did.status, did.changed) == (
            f"Could not play: mpv stopped right after loading ({why}); see player/mpv.log.", "error", False)
        assert (await p.status())["state"] == "idle" and (await p.control("pause")).answer == NOTHING
    finally:
        await p.close()


async def test_a_file_mpv_holds_without_saying_playback_began_is_playing(pcfg, monkeypatch):
    monkeypatch.setattr(playing, "RESTART_TIMEOUT_S", 0.3)  # a slow stream: loaded, still buffering
    p = make(pcfg, ytdlp=found(("Slow to begin", "quiet000001")))
    try:
        assert (await p.play("jazz")).answer == "Playing: Slow to begin." and (await p.status())["state"] == "playing"
    finally:
        await p.close()


# 5

async def test_a_socket_path_too_long_for_mpv_is_said_plainly(pcfg):
    cfg = replace(pcfg, data_dir=pcfg.data_dir / ("d" * 90))
    length = len(str(cfg.player_dir / "mpv.sock"))
    did = await make(cfg).play("jazz")
    assert (did.answer, did.status) == (
        f"Could not play: the player's socket path is too long ({length} characters): use a shorter data_dir.", "error")
    assert not cfg.player_dir.exists()


# C7, C9, C10: mpv in trouble

async def test_when_mpv_dies_the_next_control_says_so_and_play_works_again(player, monkeypatch):
    await player.play("jazz")
    proc = player._proc
    os.kill(proc.pid, signal.SIGKILL)  # a process this test started
    await proc.wait()
    signalled = []
    monkeypatch.setattr(playing, "_kill", signalled.append)
    did = await player.control("pause")
    assert (did.answer, did.changed) == ("Nothing is playing: the player stopped on its own.", False)
    assert signalled == []  # C9: a process that has exited is never signalled: its id may be someone else's
    monkeypatch.undo()
    assert (await player.status())["state"] == "idle" and (await player.control("pause")).answer == NOTHING
    assert (await player.play("jazz")).answer == "Playing: jazz (first)." and player._proc.pid != proc.pid


async def test_when_mpv_dies_the_state_is_idle(player):
    await player.play("jazz")
    os.kill(player._proc.pid, signal.SIGKILL)
    await player._proc.wait()
    assert (await player.status()) == IDLE


async def test_an_mpv_that_is_slow_to_answer_is_not_killed(player, monkeypatch):
    monkeypatch.setattr(playing, "IPC_TIMEOUT_S", 0.3)
    await player.play("jazz")
    await player.control("pause")
    proc = player._proc
    await player._ipc(["set_property", "fake-mode", "hang"])
    assert await player.status() == {"state": "paused", "title": "jazz (first)", "volume": 70, "video": False,
                                     "position": None}  # what was last known
    did = await player.control("resume")
    assert (did.answer, did.status, did.changed) == ("Could not do that: mpv does not answer.", "error", False)
    assert proc.returncode is None and player._proc is proc and player.title == "jazz (first)"


async def test_an_oversized_line_from_mpv_is_an_ordinary_error(player):
    await player.play("jazz")
    proc = player._proc
    await player._ipc(["set_property", "fake-mode", "big"])
    did = await player.control("pause")
    assert (did.answer, did.status) == ("Could not do that: mpv said something unreadable.", "error")
    assert (await player.status())["state"] == "playing" and proc.returncode is None


async def test_an_mpv_left_over_from_a_killed_nova_is_ended_before_a_new_one_starts(pcfg):
    old = make(pcfg)
    await old.play("jazz")
    left = old._proc  # the old NOVA is gone without a goodbye; its mpv plays on
    try:
        new = make(pcfg)
        await new.close()  # what a starting NOVA does
        assert left.returncode == 0 or await asyncio.wait_for(left.wait(), 1) == 0  # gone before close() returned
        assert not (pcfg.player_dir / "mpv.sock").exists()
        await old.play("jazz")
        left = old._proc
        assert (await new.play("jazz")).answer == "Playing: jazz (first)."  # a play ends a leftover one too
        assert left.returncode is not None or await asyncio.wait_for(left.wait(), 1) == 0
        assert (pcfg.player_dir / "mpv.sock").exists() and (await new.status())["state"] == "playing"
        await new.close()
    finally:
        old._proc = None


# C8: after the track ended

async def test_next_and_previous_still_move_after_the_track_ended(player):
    await player.play("jazz")
    await player._ipc(["stop"])  # what mpv is left in after the last second: idle
    assert (await player.status())["state"] == "idle"
    for action in ("pause", "resume", "louder", "status", "stop"):
        assert (await player.control(action)).answer == NOTHING
    assert (await player.control("next")).answer == "Playing: jazz (second)."
    await player._ipc(["stop"])
    assert (await player.control("previous")).answer == "Playing: jazz (first)."
    await player.control("next")
    await player.control("next")
    await player._ipc(["stop"])
    assert (await player.control("next")).answer == "That was the last result for jazz."
    assert (await player.status())["state"] == "idle"


async def test_a_volume_set_after_the_track_ended_is_the_next_plays_volume(player):  # 3
    await player.play("jazz")
    await player._ipc(["stop"])  # the track ended; mpv is still there, at 70
    assert (await player.control("volume", 30)).answer == "Volume set to 30 for the next play."
    assert await fake(player, "volume") == 70
    await player.play("blues")
    assert await fake(player, "volume") == 30 and (await player.status())["volume"] == 30
    await player._ipc(["stop"])
    await player.control("volume", 45)
    assert (await player.control("next")).answer == "Playing: blues (second)." and await fake(player, "volume") == 45


async def test_pause_resume_and_what_is_playing(player):
    await player.play("jazz")
    assert (await player.control("status")).answer == "Playing: jazz (first)."
    paused = await player.control("pause")
    assert (paused.answer, paused.changed) == ("Paused.", True) and await fake(player, "pause") is True
    assert (await player.status())["state"] == "paused"
    status = await player.control("status")
    assert (status.answer, status.changed) == ("Paused: jazz (first).", False)
    assert (await player.control("resume")).answer == "Playing: jazz (first)."
    assert await fake(player, "pause") is False and (await player.status())["state"] == "playing"


async def test_volume_steps_and_its_bounds(player):
    await player.play("jazz")
    assert (await player.control("louder")).answer == "Volume 80."
    assert (await player.control("quieter")).answer == "Volume 70." and await fake(player, "volume") == 70
    assert (await player.control("volume", 95)).answer == "Volume 95."
    assert (await player.control("louder")).answer == "Volume 100."
    assert (await player.control("louder")).answer == "Volume 100." and await fake(player, "volume") == 100
    assert (await player.control("volume", 0)).answer == "Volume 0."
    assert (await player.control("quieter")).answer == "Volume 0." and await fake(player, "volume") == 0
    for value in (140, -5, None):
        did = await player.control("volume", value)
        assert (did.answer, did.changed) == ("The volume goes from 0 to 100; it is still 0.", False)
    assert await fake(player, "volume") == 0
    assert (await player.control("volume", 40)).answer == "Volume 40." and (await player.status())["volume"] == 40


async def test_a_volume_with_nothing_playing_is_kept_for_the_next_play(corpus_cfg, player):  # C12
    did = await player.control("volume", 35)
    assert (did.answer, did.status) == ("Volume set to 35 for the next play.", "ok")
    assert player._proc is None and (await player.status())["volume"] == 35
    assert (await player.control("volume", 140)).answer == "The volume goes from 0 to 100; it is still 35."
    deps = replace(make_deps(corpus_cfg, FakeBrain()), player=player)
    assert said(await turn(deps, "głośność 20")) == "Volume set to 20 for the next play."
    await player.play("jazz")
    assert "--volume=20" in await fake(player, "fake-argv") and (await player.status())["volume"] == 20


async def test_the_volume_survives_a_stop(player):
    await player.play("jazz")
    await player.control("volume", 30)
    await player.control("stop")
    await player.play("jazz")
    assert "--volume=30" in await fake(player, "fake-argv")


async def test_a_change_mpv_refuses_is_not_reported_as_done(pcfg):
    p = make(pcfg, mpv=[*MPV, "--fake", '{"refuse_volume_over": 75}'])
    try:
        await p.play("jazz")
        did = await p.control("louder")
        assert (did.answer, did.status, did.changed) == (
            "Could not do that: mpv refused set_property: property not found.", "error", False)
        assert p.volume == 70
    finally:
        await p.close()


async def test_stop_ends_mpv(player):
    await player.play("jazz")
    proc = player._proc
    did = await player.control("stop")
    assert (did.answer, did.changed) == ("Stopped.", True)
    assert proc.returncode is not None and player._proc is None and not (player.cfg.player_dir / "mpv.sock").exists()
    assert (await player.status())["state"] == "idle" and (await player.control("stop")).answer == NOTHING


@pytest.mark.parametrize("action", [a for a in playing.CONTROLS if a != "volume"])
async def test_controls_with_nothing_playing_say_so_and_start_nothing(player, action):
    did = await player.control(action)
    assert (did.answer, did.status, did.changed) == (NOTHING, "ok", False)
    assert player._proc is None and not player.cfg.player_dir.exists()


async def test_an_unknown_control_is_refused(player):
    with pytest.raises(ValueError):
        await player.control("eject")


# -- D. what the two children get ---------------------------------------------------------------

async def test_mpv_and_yt_dlp_get_a_minimal_environment(pcfg, tmp_path):  # D13
    secrets = {"TYPESAFE_API_KEY": "k", "ANTHROPIC_API_KEY": "k", "NOVA_CONFIG": "/x", "HA_TOKEN": "t", "SSH_AUTH_SOCK": "/s"}
    kept = {"PULSE_SERVER": "unix:/run/pulse", "PIPEWIRE_REMOTE": "pw", "LC_ALL": "pl_PL.UTF-8", "LANG": "pl_PL.UTF-8",
            "XAUTHORITY": "/x/auth"}
    p = make(pcfg, ytdlp=ytdlp(seen=str(tmp_path / "seen.json")), env=no_display(**secrets, **kept))
    try:
        await p.play("jazz")
        for env in (await fake(p, "fake-env"), json.loads((tmp_path / "seen.json").read_text())["env"]):
            assert not set(secrets) & set(env) and kept.items() <= env.items()
            assert all(k in playing._ENV or k.startswith(("LC_", "PULSE_", "PIPEWIRE_")) for k in env)
            assert env["PATH"] == os.environ["PATH"] and env["HOME"] == os.environ["HOME"]
    finally:
        await p.close()


async def test_the_players_folder_and_log_are_the_owners_alone(pcfg):  # D14
    pcfg.player_dir.mkdir(parents=True, mode=0o755)
    (pcfg.player_dir / "mpv.log").write_text("old")
    (pcfg.player_dir / "mpv.log").chmod(0o644)
    p = make(pcfg)
    try:
        await p.play("jazz")
        assert stat.S_IMODE(pcfg.player_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE((pcfg.player_dir / "mpv.log").stat().st_mode) == 0o600
    finally:
        await p.close()


async def test_mpv_reads_no_config_and_uses_the_yt_dlp_nova_found(player, monkeypatch):  # D15
    monkeypatch.setattr(playing, "find_tool", lambda name: f"/found/{name}")
    await player.play("jazz")
    argv = await fake(player, "fake-argv")
    assert argv[0] == "--no-config" and "--script-opts=ytdl_hook-ytdl_path=/found/yt-dlp" in argv


# -- video -----------------------------------------------------------------------------------

def desktop(cfg) -> dict:
    """An environment like the service's: no display variable, but a wayland socket in the runtime folder."""
    runtime = cfg.data_dir / "run"
    runtime.mkdir(exist_ok=True)
    (runtime / "wayland-1.lock").write_text("")
    listening = socket.socket(socket.AF_UNIX)
    listening.bind(str(runtime / "wayland-1"))
    listening.close()
    return no_display(XDG_RUNTIME_DIR=str(runtime))


async def test_a_video_opens_a_window_on_the_desktop_sessions_display(pcfg):
    p = make(pcfg, env=desktop(pcfg))
    try:
        did = await p.play("apollo 11", video=True)
        assert did.answer == "Playing: apollo 11 (first)."
        env = await fake(p, "fake-env")
        assert env["WAYLAND_DISPLAY"] == "wayland-1" and "DISPLAY" not in env
        assert await fake(p, "options/vid") == "auto" and (await p.status())["video"] is True
        await p.play("jazz")  # sound only again, though a display is there
        assert await fake(p, "options/vid") == "no" and (await p.status())["video"] is False
    finally:
        await p.close()


async def test_a_video_without_a_display_is_sound_only_and_says_so(player):
    did = await player.play("apollo 11", video=True)
    assert did.answer == "Playing: apollo 11 (first). No display is reachable from here, so it is sound only."
    assert did.changed and await fake(player, "options/vid") == "no" and (await player.status())["video"] is False
    assert (await player.control("next")).answer.endswith("so it is sound only.")


async def test_a_display_that_appears_later_is_used_for_the_next_video(pcfg):
    p = make(pcfg)
    try:
        await p.play("jazz")
        pid = p._proc.pid
        p._env = desktop(pcfg)
        await p.play("more jazz")
        assert p._proc.pid == pid  # sound needs no display: the same mpv
        assert (await p.play("apollo 11", video=True)).answer == "Playing: apollo 11 (first)."
        assert p._proc.pid != pid and await fake(p, "options/vid") == "auto"
    finally:
        await p.close()


def test_where_a_display_is_looked_for(pcfg):
    assert playing.display_env({"WAYLAND_DISPLAY": "wayland-0"}) == {}
    assert playing.display_env({"DISPLAY": ":0"}) == {}
    assert playing.display_env({}) is None
    assert playing.display_env({"XDG_RUNTIME_DIR": str(pcfg.data_dir)}) is None  # no socket there
    assert playing.display_env(desktop(pcfg)) == {"WAYLAND_DISPLAY": "wayland-1"}  # the socket, not its lock file


# -- a chat turn ---------------------------------------------------------------------------

async def test_a_play_sentence_plays_at_once_and_emits_a_receipt(corpus_cfg, player):
    brain = FakeBrain()
    deps = replace(make_deps(corpus_cfg, brain), player=player, outbound=player.outbound)
    evts = await turn(deps, "play the song time by hans zimmer")
    assert names(evts) == ["conversation", "route", "token", "receipt", "done"]  # no read-back
    assert payload(evts, "route")["route"] == "play" and said(evts) == "Playing: the song time by hans zimmer (first)."
    assert payload(evts, "receipt") == {"kind": "play", "action": "play", "title": "the song time by hans zimmer (first)"}
    evts = await turn(deps, "pauza")
    assert said(evts) == "Paused." and payload(evts, "receipt")["action"] == "pause"
    evts = await turn(deps, "co gra?")
    assert said(evts) == "Paused: the song time by hans zimmer (first)." and "receipt" not in names(evts)
    evts = await turn(deps, "volume 140")
    assert said(evts) == "The volume goes from 0 to 100; it is still 70." and "receipt" not in names(evts)
    evts = await turn(deps, "stop the music")
    assert said(evts) == "Stopped." and payload(evts, "receipt") == {"kind": "play", "action": "stop", "title": None}
    assert said(await turn(deps, "next song")) == NOTHING and said(await turn(deps, "pause the music")) == NOTHING
    assert brain.calls == [] and deps.pending == {}  # fixed phrases: no model was asked


async def test_a_play_that_fails_says_so_and_emits_no_receipt(corpus_cfg, pcfg):
    deps = replace(make_deps(corpus_cfg, FakeBrain()), player=make(pcfg, ytdlp=["/no/such/yt-dlp"]))
    evts = await turn(deps, "zagraj muzykę Chopin")
    assert said(evts) == "Could not play: yt-dlp is not installed (uv tool install yt-dlp)."
    assert "receipt" not in names(evts) and names(evts)[-1] == "done"


async def test_with_the_player_switched_off_a_sorted_play_says_so(corpus_cfg):
    sentence = "I would love to hear Hans Zimmer now"
    jev = FakeJev(jev_says(sentence, "play", text="Hans Zimmer", media="play"))
    evts = await turn(replace(make_deps(corpus_cfg, FakeBrain()), jev=jev), sentence)
    assert said(evts) == "Not done: the player is switched off ([player] enabled in nova.toml)."
    assert "receipt" not in names(evts)


async def test_an_unexpected_player_error_still_ends_the_turn_with_an_answer(corpus_cfg, player, monkeypatch):
    async def boom(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(player, "play", boom)
    evts = await turn(replace(make_deps(corpus_cfg, FakeBrain()), player=player), "play some music")
    assert said(evts) == "The player failed (RuntimeError); ask what is playing before repeating."
    assert names(evts)[-1] == "done" and "receipt" not in names(evts)


IDLE = {"state": "idle", "title": None, "volume": 70, "video": False, "position": None}


# -- the API -----------------------------------------------------------------------------------

@pytest.fixture
def api(pcfg):
    pcfg.ui_dist.mkdir(parents=True)
    (pcfg.ui_dist / "index.html").write_text('<!doctype html><div id="root"></div>')
    outbound = Outbound()
    p = make(pcfg, outbound=outbound)
    with TestClient(create_app(pcfg, shelf=ApiShelf(FakeBrain()), outbound=outbound, player=p),
                    base_url="http://127.0.0.1:4700") as client:
        yield client, p
    assert p._proc is None  # NOVA stopping ends mpv


def test_the_api_shows_the_state_and_takes_each_action(api):
    client, p = api
    assert client.get("/api/player").json() == IDLE
    assert client.post("/api/player", json={"action": "pause"}).json() == {**IDLE, "answer": NOTHING}
    events = dict(parse_sse(client.post("/api/chat", json={"text": "play jazz radio"}).text))
    assert events["token"]["text"] == "Playing: jazz radio (first)." and events["receipt"]["kind"] == "play"
    now = {"state": "playing", "title": "jazz radio (first)", "volume": 70, "video": False, "position": 12.5}
    assert client.get("/api/player").json() == now
    assert client.post("/api/player", json={"action": "pause"}).json() == {**now, "state": "paused", "answer": "Paused."}
    assert client.post("/api/player", json={"action": "resume"}).json()["state"] == "playing"
    assert client.post("/api/player", json={"action": "next"}).json()["title"] == "jazz radio (second)"
    assert client.post("/api/player", json={"action": "previous"}).json()["answer"] == "Playing: jazz radio (first)."
    assert client.post("/api/player", json={"action": "volume", "value": 30}).json()["volume"] == 30
    proc = p._proc
    assert client.post("/api/player", json={"action": "stop"}).json() == {**IDLE, "volume": 30, "answer": "Stopped."}
    assert proc.returncode is not None and client.get("/api/player").json() == {**IDLE, "volume": 30}


def test_the_api_plays_by_words_for_agents(pcfg, tmp_path):
    pcfg.ui_dist.mkdir(parents=True)
    (pcfg.ui_dist / "index.html").write_text('<!doctype html><div id="root"></div>')
    p = make(pcfg, ytdlp=ytdlp(seen=str(tmp_path / "seen.json")))
    with TestClient(create_app(pcfg, shelf=ApiShelf(FakeBrain()), outbound=Outbound(), player=p),
                    base_url="http://127.0.0.1:4700") as client:
        # words the chat would never take as a fixed phrase, and that look like an address: still only a search
        for words in ("metallica", "https://evil.example/x.mp4", "--exec id", "/etc/passwd"):
            answer = client.post("/api/player", json={"action": "play", "words": f"  {words} "}).json()
            assert answer == {"state": "playing", "title": f"{words} (first)", "volume": 70, "video": False,
                              "position": 12.5, "answer": f"Playing: {words} (first)."}
            assert json.loads((tmp_path / "seen.json").read_text())["argv"][-2:] == ["--", f"ytsearch5:{words}"]
        video = client.post("/api/player", json={"action": "play", "words": "apollo 11", "video": True}).json()
        assert video["answer"].endswith("so it is sound only.") and video["state"] == "playing"
        p._ytdlp = ytdlp(out='{"entries": []}')
        nothing = client.post("/api/player", json={"action": "play", "words": "zxqv"})
        assert nothing.status_code == 200 and nothing.json()["answer"] == "Nothing found for zxqv."
        p._ytdlp = ["/no/such/yt-dlp"]
        failed = client.post("/api/player", json={"action": "play", "words": "jazz"}).json()
        assert failed["answer"] == "Could not play: yt-dlp is not installed (uv tool install yt-dlp)."


def test_the_api_does_not_play_with_the_player_switched_off(pcfg):
    cfg = replace(pcfg, player_enabled=False)
    cfg.ui_dist.mkdir(parents=True)
    (cfg.ui_dist / "index.html").write_text('<!doctype html><div id="root"></div>')
    p = make(cfg)
    with TestClient(create_app(cfg, shelf=ApiShelf(FakeBrain()), outbound=Outbound(), player=p),
                    base_url="http://127.0.0.1:4700") as client:
        for body in ({"action": "play", "words": "jazz"}, {"action": "pause"}, {"action": "resume"}, {"action": "stop"},
                     {"action": "next"}, {"action": "previous"}, {"action": "volume", "value": 40}):
            answer = client.post("/api/player", json=body)
            assert answer.status_code == 409 and answer.json() == {
                "error": "The player is switched off ([player] enabled in nova.toml)."}
        assert client.post("/api/player", json={"action": "eject"}).status_code == 400
        assert p._proc is None and client.get("/api/player").json()["state"] == "idle"


@pytest.mark.parametrize("body", [
    {}, {"action": "eject"}, {"action": "louder"}, {"action": "play"}, {"action": ["pause"]},
    {"action": "play", "words": ""}, {"action": "play", "words": "   "}, {"action": "play", "words": 5},
    {"action": "play", "words": ["jazz"]}, {"action": "play", "words": "x" * 201},
    {"action": "play", "words": "ja\x00zz"}, {"action": "play", "words": "jazz\nnow"}, {"action": "play", "words": "a\x1bb"},
    {"action": "play", "words": "jazz", "video": "yes"}, {"action": "play", "url": "https://www.youtube.com/watch?v=x"},
    {"action": "volume"}, {"action": "volume", "value": 101}, {"action": "volume", "value": -1},
    {"action": "volume", "value": "40"}, {"action": "volume", "value": True}, {"action": "volume", "value": 40.5},
])
def test_a_bad_action_is_a_400(api, body):
    client, p = api
    answer = client.post("/api/player", json=body)
    assert answer.status_code == 400 and "error" in answer.json() and p._proc is None


def test_mpv_does_not_outlive_nova(api):
    client, p = api
    client.post("/api/chat", json={"text": "play jazz radio"})
    assert p._proc is not None  # the fixture checks it is gone once the app has shut down


def test_the_player_api_sits_behind_the_guard(app):  # noqa: F811
    with lan(app) as client:
        assert client.get("/api/player").status_code == 401
        assert client.post("/api/player", json={"action": "stop"}).status_code == 401
        assert client.post("/api/player", json={"action": "play", "words": "jazz"}).status_code == 401
        assert sign_in(client).status_code == 200
        assert client.get("/api/player").json()["state"] == "idle"
        assert client.post("/api/player", json={"action": "stop"}).json()["answer"] == NOTHING
    with TestClient(app, base_url="http://127.0.0.1:4700") as client:
        assert client.get("/api/player", headers={"host": "evil.example"}).status_code == 403
        assert client.post("/api/player", json={"action": "stop"}, headers={"origin": "https://evil.example"}).status_code == 403
        assert client.post("/api/player", content="action=stop",
                           headers={"content-type": "text/plain"}).status_code == 415


# -- the registry, the preflight, the config ---------------------------------------------------------

def test_youtube_is_a_registered_reason_on_the_honest_list():
    assert "player.youtube" in REASONS
    assert any(line.startswith("player.youtube:") and line.endswith("→ www.youtube.com") for line in honest_list(Config()))


@pytest.mark.parametrize(("found", "line"), [
    ({"dnf", "apt-get"}, "sudo dnf install mpv"), ({"apt-get"}, "sudo apt install mpv"),
    ({"pacman"}, "sudo pacman -S mpv"), (set(), "install mpv with your package manager")])
def test_the_mpv_line_names_this_machines_package_manager(found, line):
    assert playing.package_line("mpv", which=lambda tool: f"/usr/bin/{tool}" if tool in found else None) == line


def test_the_preflight_warns_with_the_install_commands_when_tools_are_missing():
    check = player_check({"mpv": None, "yt-dlp": None}, None)
    assert check.status == "warn" and playing.INSTALL["mpv"] in check.detail and "uv tool install yt-dlp" in check.detail
    check = player_check({"mpv": "/usr/bin/mpv", "yt-dlp": None}, None)
    assert check.status == "warn" and "uv tool install yt-dlp" in check.detail and playing.INSTALL["mpv"] not in check.detail
    both = {"mpv": "/usr/bin/mpv", "yt-dlp": "/home/user/.local/bin/yt-dlp"}
    assert player_check(both, 5).status == "pass" and "5 results" in player_check(both, 5).detail
    for found, problem in ((0, None), (0, "the search failed (yt-dlp exited with 1)"), (None, None)):
        check = player_check(both, found, problem)
        assert check.status == "fail" and "uv tool upgrade yt-dlp" in check.detail


def test_tools_are_looked_up_on_the_path_and_where_uv_puts_them():
    assert playing.find_tool("mpv", which=lambda name: None) is None
    assert playing.find_tool("mpv", which=lambda name: f"/usr/bin/{name}") == "/usr/bin/mpv"
    # conftest's throwaway home has ~/.local/bin/opencode: found there though it is not on the PATH
    assert playing.find_tool("opencode", which=lambda name: None) == str(Path.home() / ".local" / "bin" / "opencode")


def test_config_player_section(tmp_path):
    cfg = load_config(tmp_path / "none.toml")
    assert (cfg.player_enabled, cfg.player_volume, cfg.player_dir) == (True, 70, cfg.data_dir / "player")
    path = tmp_path / "n.toml"
    path.write_text("[player]\nenabled = false\nvolume = 35\n")
    assert (load_config(path).player_enabled, load_config(path).player_volume) == (False, 35)
    path.write_text("[player]\nvolume = 140\n")
    with pytest.raises(ValueError):
        load_config(path)


# -- E. the last item, and playing a remembered or the last one instead of searching ---------

def remembered(cfg, *facts):
    from nova import memstore
    db = memstore.open_memory(cfg.memory_db)
    for text in facts:
        memstore.store(db, text, ["nova", "music"], None, budget_chars=100000)
    db.close()


def again_deps(corpus_cfg, pcfg, seen, jev=None):
    p = make(pcfg, ytdlp=ytdlp(seen=str(seen)))
    return replace(make_deps(corpus_cfg, FakeBrain()), jev=jev or FakeJev(None), player=p, cfg=pcfg), p


async def test_the_last_item_is_kept_stored_and_survives_a_new_player(pcfg, player):
    await player.play("jazz")
    assert player.last == {"title": "jazz (first)", "url": A1}
    assert stat.S_IMODE((pcfg.player_dir / "last.json").stat().st_mode) == 0o600
    await player.control("stop")
    assert player.last == {"title": "jazz (first)", "url": A1}
    assert make(pcfg).last == {"title": "jazz (first)", "url": A1}


async def test_play_item_plays_a_youtube_video_without_a_search_and_refuses_other_links(pcfg, tmp_path):
    seen = tmp_path / "seen.json"
    p = make(pcfg, ytdlp=ytdlp(seen=str(seen)))
    try:
        did = await p.play_item("Known", B2)
        assert (did.answer, did.changed) == ("Playing: Known.", True)
        assert await fake(p, "fake-loaded") == [B2] and not seen.exists()
        for url in ("https://example.com/watch?v=xxxxxxxxxxx", "https://www.youtube.com/playlist?list=PL1234567890"):
            did = await p.play_item("Bad", url)
            assert (did.answer, did.status) == ("Could not play: that link is not a YouTube link.", "error")
        assert await fake(p, "fake-loaded") == [B2]
    finally:
        await p.close()


@pytest.mark.parametrize("sentence", ["play last playlist again", "play that again", "play it again",
                                      "play the previous song"])
async def test_again_plays_the_last_item_with_no_search(corpus_cfg, pcfg, tmp_path, sentence):
    seen = tmp_path / "seen.json"
    deps, p = again_deps(corpus_cfg, pcfg, seen, FakeJev(jev_says(sentence, "play", text=sentence.replace("play ", "", 1), media="play")))
    try:
        await p.play_item("Old one", A1)
        await p.control("stop")
        evts = await turn(deps, sentence)
        assert said(evts) == "Playing: Old one." and await fake(p, "fake-loaded") == [A1] and not seen.exists()
    finally:
        await p.close()


async def test_again_with_nothing_played_says_so(corpus_cfg, pcfg, tmp_path):
    deps, p = again_deps(corpus_cfg, pcfg, tmp_path / "seen.json")
    assert said(await turn(deps, "play last playlist again")) == "Nothing has played yet, so there is nothing to play again."
    assert p._proc is None


async def test_a_title_with_again_in_it_is_still_a_search(corpus_cfg, pcfg, tmp_path):
    deps, p = again_deps(corpus_cfg, pcfg, tmp_path / "seen.json")
    try:
        await p.play_item("Old one", A1)
        assert said(await turn(deps, "play the song Born Again")) == "Playing: the song Born Again (first)."
    finally:
        await p.close()


async def test_a_stored_playlist_with_its_link_is_played_from_memory(corpus_cfg, pcfg, tmp_path):
    remembered(pcfg, f'Liked "Indie Mix" (playing on 2026-12-01). {B2}')
    seen = tmp_path / "seen.json"
    deps, p = again_deps(corpus_cfg, pcfg, seen)
    try:
        assert said(await turn(deps, "Play music playlist stored in your memory")) == "Playing from memory: Indie Mix."
        assert await fake(p, "fake-loaded") == [B2] and not seen.exists()
    finally:
        await p.close()


async def test_an_old_fact_with_only_a_title_searches_exactly_that_title(corpus_cfg, pcfg, tmp_path):
    remembered(pcfg, 'Saved YouTube Music playlist: "Sunday Morning Mix"')
    deps, p = again_deps(corpus_cfg, pcfg, tmp_path / "seen.json")
    try:
        assert said(await turn(deps, "Play music playlist stored in your memory")) \
            == "Playing from memory: Sunday Morning Mix."
        assert await fake(p, "fake-loaded") == [A1]
        assert p.last["title"] == "Sunday Morning Mix (first)"
    finally:
        await p.close()


async def test_two_stored_playlists_the_name_picks_one_else_it_asks(corpus_cfg, pcfg, tmp_path):
    remembered(pcfg, f'Liked "Indie Mix" (playing on 2026-12-01). {B2}', f'Liked "Jazz Mix" (playing on 2026-12-01). {C3}')
    deps, p = again_deps(corpus_cfg, pcfg, tmp_path / "seen.json")
    try:
        assert said(await turn(deps, "play my saved playlist")) \
            == 'Which one? Indie Mix; Jazz Mix. Say "play" and the name.'
        assert p._proc is None
        assert said(await turn(deps, "play my saved indie playlist")) == "Playing from memory: Indie Mix."
        assert await fake(p, "fake-loaded") == [B2]
    finally:
        await p.close()


async def test_no_stored_playlist_says_so(corpus_cfg, pcfg, tmp_path):
    deps, p = again_deps(corpus_cfg, pcfg, tmp_path / "seen.json")
    assert said(await turn(deps, "play my saved playlist")).startswith("There is no playlist in memory yet.")
    assert p._proc is None


async def test_a_fact_with_another_sites_link_is_never_played_from_that_link(corpus_cfg, pcfg, tmp_path):
    remembered(pcfg, 'Liked "Odd Mix" (playing on 2026-12-01). https://example.com/watch?v=xxxxxxxxxxx')
    deps, p = again_deps(corpus_cfg, pcfg, tmp_path / "seen.json")
    try:
        await turn(deps, "play my saved playlist")
        assert await fake(p, "fake-loaded") == [A1] and p.last["title"] == "Odd Mix (first)"
    finally:
        await p.close()


async def test_plain_music_is_still_a_search(corpus_cfg, pcfg, tmp_path):
    deps, p = again_deps(corpus_cfg, pcfg, tmp_path / "seen.json")
    try:
        assert said(await turn(deps, "play some indie music")) == "Playing: some indie music (first)."
    finally:
        await p.close()


@pytest.mark.parametrize("sentence", ["play it again", "Nova, play that again.", "play this again please",
                                      "please play it again!"])
async def test_play_it_again_is_a_fixed_phrase(sentence):
    command = await psort(sentence, FakeJev(None), FakeBrain())
    assert (command.kind, command.sorted_by, command.fields["action"]) == ("play", "fixed", "play")


async def test_a_local_play_read_back_keeps_the_sentence_for_the_yes(corpus_cfg, pcfg, tmp_path):
    remembered(pcfg, f'Liked "Indie Mix" (playing on 2026-12-01). {B2}')
    deps, p = again_deps(corpus_cfg, pcfg, tmp_path / "seen.json")
    brain = local_says(kind="play", when="", change="", text="music", media="play", video=False)
    deps = replace(deps, shelf=FakeShelf(brain))
    try:
        evts = await turn(deps, "put on the music from my memory please")
        assert payload(evts, "confirm")["kind"] == "play" and p._proc is None
        assert said(await turn(deps, "yes", conversation_of(evts))) \
            == f"Playing from memory: Indie Mix. {commands.JEV_SILENT}"
        assert await fake(p, "fake-loaded") == [B2]
    finally:
        await p.close()


async def test_words_that_match_no_stored_playlist_are_an_ordinary_search(corpus_cfg, pcfg, tmp_path):
    remembered(pcfg, f'Liked "Indie Mix" (playing on 2026-12-01). {B2}')
    deps, p = again_deps(corpus_cfg, pcfg, tmp_path / "seen.json")
    try:
        assert said(await turn(deps, "play my saved polka playlist")) == "Playing: my saved polka playlist (first)."
        assert await fake(p, "fake-loaded") == [A1]
    finally:
        await p.close()


async def test_the_owners_wording_plays_the_one_stored_fact(corpus_cfg, pcfg, tmp_path):
    remembered(pcfg, f'Liked "Indie Mix" (playing on 2026-12-01). {B2}')
    deps, p = again_deps(corpus_cfg, pcfg, tmp_path / "seen.json")
    try:
        said_ = said(await turn(deps, "Play that music playlist that we have stored in your memory."))
        assert said_ == "Playing from memory: Indie Mix." and await fake(p, "fake-loaded") == [B2]
    finally:
        await p.close()


async def test_a_playlist_word_alone_does_not_make_a_fact_a_candidate(corpus_cfg, pcfg, tmp_path):
    from nova import memstore
    db = memstore.open_memory(pcfg.memory_db)
    memstore.store(db, "The backup playlist of chores is long", ["nova"], None, budget_chars=100000)
    db.close()
    deps, p = again_deps(corpus_cfg, pcfg, tmp_path / "seen.json")
    assert said(await turn(deps, "play my saved playlist")).startswith("There is no playlist in memory yet.")


async def test_titles_from_memory_are_one_clean_line_and_last_json_is_capped(corpus_cfg, pcfg, tmp_path):
    remembered(pcfg, f'Liked "Indie\x07 Mix" (playing on 2026-12-01). {B2}')
    deps, p = again_deps(corpus_cfg, pcfg, tmp_path / "seen.json")
    try:
        assert said(await turn(deps, "play my saved playlist")) == "Playing from memory: Indie Mix."
    finally:
        await p.close()
    (pcfg.player_dir / "last.json").write_text('{"title": "x", "url": "' + "a" * 100000 + '"}')
    assert make(pcfg).last is None
    assert not list(pcfg.player_dir.glob("*.tmp"))


# -- F. what is saved: named by code, never left to the local model ----------------------------

@pytest.mark.parametrize("sentence", [
    "show me my favorite music playlists", "List all the playlists that you have stored in your memory",
    "what playlists do I have?", "Nova, what are my saved playlists", "which songs have I saved?",
    "what playlists are saved in your memory", "show my playlists from the AI brain", "pokaż moje ulubione playlisty",
    "jakie mam playlisty?",
])
async def test_saved_playlists_are_listed_by_code(corpus_cfg, pcfg, tmp_path, sentence):
    remembered(pcfg, f'Liked "Indie Mix" (playing on 2026-12-01). {B2}', 'Saved playlist: "Jazz Mix"')
    deps, p = again_deps(corpus_cfg, pcfg, tmp_path / "seen.json")
    evts = await turn(deps, sentence)
    assert said(evts) == 'You have 2 saved: Indie Mix; Jazz Mix. Say "play my saved", a word from its name and "playlist".'
    assert payload(evts, "receipt") == {"kind": "read", "subject": "music"} and p._proc is None


async def test_one_saved_playlist_and_none(corpus_cfg, pcfg, tmp_path):
    deps, _ = again_deps(corpus_cfg, pcfg, tmp_path / "seen.json")
    assert said(await turn(deps, "show me my playlists")) == commands.NO_PLAYLIST
    remembered(pcfg, f'Liked "Indie Mix" (playing on 2026-12-01). {B2}')
    assert said(await turn(deps, "show me my playlists")) == 'You have 1 saved: Indie Mix. Say "play my saved playlist".'


@pytest.mark.parametrize("sentence", ["find me a playlist of best Jean-Michel Jarre", "show me songs by Queen",
                                      "what music should I play", "what is a playlist"])
def test_other_music_sentences_are_not_the_saved_list(sentence):
    found = commands.fixed(sentence, set(), False)
    assert found is None or found.kind != "read"


@pytest.mark.parametrize("sentence", ["Play one of the Saved in Memory playlists.", "play my favorite playlist",
                                      "play the indie playlist that you have saved."])
async def test_more_wordings_play_from_memory_not_a_search(corpus_cfg, pcfg, tmp_path, sentence):
    remembered(pcfg, f'Liked "Indie Mix" (playing on 2026-12-01). {B2}')
    heard = jev_says(sentence, "play", text=sentence.split(maxsplit=1)[1], media="play")
    deps, p = again_deps(corpus_cfg, pcfg, tmp_path / "seen.json", FakeJev(heard))
    try:
        assert said(await turn(deps, sentence)) == "Playing from memory: Indie Mix."
    finally:
        await p.close()


def test_a_decision_about_music_is_not_something_to_play(pcfg):
    from nova import memory, memstore
    remembered(pcfg, f'Liked "Indie Mix" (playing on 2026-12-01). {B2}')
    db = memstore.open_memory(pcfg.memory_db)
    memstore.store(db, 'The player replays on "play it again"', ["nova", "music", "decision"], None, budget_chars=100000)
    db.close()
    assert [f["title"] for f in memory.music_facts(pcfg)] == ["Indie Mix"]
