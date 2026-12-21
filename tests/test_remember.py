"""A smart "remember": the fact is composed in code (now playing, the last answer), too little is a question."""
from dataclasses import replace
from datetime import date, datetime

import pytest

from nova import chat, memstore
from nova.memory import compose
from test_chat import FakeBrain, events, make_deps, names, payload
from test_commands import FakeJev, local_says

TITLE = "Lofi Girl - beats to relax"
TODAY = date(2026, 12, 1)


URL = "https://www.youtube.com/watch?v=aaaaaaaaaa1"


class FakePlayer:
    def __init__(self, title, played=None):
        self.title = title
        self.last = played or ({"title": title, "url": URL} if title else None)

    async def status(self):
        return {"state": "playing" if self.title else "idle"}


def setup(corpus_cfg, title=None, brain=None, played=None):
    kept = []

    async def remember(text, tags=()):
        kept.append((text, list(tags)))
        return {"id": f"id{len(kept)}", "node": {"id": f"fact:id{len(kept)}"}}

    deps = make_deps(corpus_cfg, brain or FakeBrain(), remember)
    deps = replace(deps, player=FakePlayer(title, played), now=lambda: datetime(2026, 12, 1, 9, 0).astimezone())
    return deps, kept


def said(evts):
    return "".join(data["text"] for name, data in evts if name == "token")


@pytest.mark.parametrize("sentence", [
    "Remember the playlist you're playing right now",
    "Hey Noah, remember this song",
    "hey nova remember what's playing",
    "ok nova, remember the current song",
])
async def test_now_playing_is_resolved(corpus_cfg, sentence):
    deps, kept = setup(corpus_cfg, TITLE)
    evts = await events(deps, sentence)
    fact = f'Liked "{TITLE}" (playing on 2026-12-01). {URL}'
    assert kept == [(fact, ["music"])] and said(evts) == f"Saved: {fact}"


async def test_now_playing_with_nothing_playing_asks(corpus_cfg):
    deps, kept = setup(corpus_cfg, None)
    evts = await events(deps, "Remember the playlist you're playing right now")
    assert kept == [] and said(evts).startswith("Nothing is playing right now") and "receipt" not in names(evts)


def test_words_after_the_song_are_kept():
    made = compose("this song for the party", playing={"title": TITLE, "url": URL}, last=None, today=TODAY)
    assert made.fact == f'"{TITLE}" (playing on 2026-12-01): for the party. {URL}' and made.tags == ["music"]


async def test_that_stores_the_last_answer(corpus_cfg):
    deps, kept = setup(corpus_cfg, None)
    evts = await events(deps, "what is the sky")
    await events(deps, "remember that", payload(evts, "conversation")["id"])
    assert kept == [("Q: what is the sky A: An answer.", [])]


async def test_that_without_an_earlier_answer_asks(corpus_cfg):
    deps, kept = setup(corpus_cfg)
    assert said(await events(deps, "remember that")).startswith("Remember what? There is no earlier answer")
    assert kept == []


@pytest.mark.parametrize("sentence", ["remember the code", "remember the playlist", "remember this thing"])
async def test_too_little_is_a_question(corpus_cfg, sentence):
    deps, kept = setup(corpus_cfg)
    assert said(await events(deps, sentence)).startswith('What about "')
    assert kept == []


@pytest.mark.parametrize("sentence,fact", [
    ("remember that the backup runs at 2 am", "the backup runs at 2 am"),
    ("note to self buy milk tomorrow", "buy milk tomorrow"),
    ("keep in mind I park on level 3", "I park on level 3"),
    ("note that the door sticks", "the door sticks"),
])
async def test_plain_facts_are_stored_as_said(corpus_cfg, sentence, fact):
    deps, kept = setup(corpus_cfg)
    assert said(await events(deps, sentence)) == f"Saved: {fact}" and kept == [(fact, [])]


@pytest.mark.parametrize("sentence", ["do you remember the playlist?", "remember when we fixed the voice?",
                                      "remember the playlist you played?"])
async def test_questions_are_not_captured(corpus_cfg, sentence):
    deps, kept = setup(corpus_cfg)
    evts = await events(deps, sentence)
    assert kept == [] and payload(evts, "route")["route"] in ("chat", "smalltalk")


async def test_a_duplicate_is_not_stored_again(corpus_cfg):
    db = memstore.open_memory(corpus_cfg.memory_db)
    memstore.store(db, "The backup runs at  2 AM", ["nova"], None, budget_chars=10_000)
    db.close()
    deps, kept = setup(corpus_cfg)
    assert said(await events(deps, "remember that the backup runs at 2 am")) == "Already saved: the backup runs at 2 am"
    assert kept == []


async def test_a_sorted_remember_goes_through_compose(corpus_cfg):
    deps, kept = setup(corpus_cfg, brain=local_says(kind="remember", text="playlist", when="", change=""))
    evts = await events(replace(deps, jev=FakeJev(None)), "make a note playlist")
    assert kept == [] and (said(evts).startswith('What about "playlist"'))


# -- review round 1

@pytest.mark.parametrize("sentence,fact", [
    ("remember: the backup runs at 2", "the backup runs at 2"),
    ("note to self buy milk", "buy milk"),
    ("note to self call mom", "call mom"),
    ("remember that this song is by Daft Punk", "this song is by Daft Punk"),
])
async def test_review_plain_captures(corpus_cfg, sentence, fact):
    deps, kept = setup(corpus_cfg, TITLE)
    assert said(await events(deps, sentence)) == f"Saved: {fact}" and kept == [(fact, [])]


@pytest.mark.parametrize("sentence", ["save that for later", "save this page for later",
                                      "remember what we decided about the voice", "remember the time we fixed it"])
async def test_review_not_captures(corpus_cfg, sentence):
    deps, kept = setup(corpus_cfg)
    evts = await events(deps, sentence)
    assert kept == [] and payload(evts, "route")["route"] in ("chat", "smalltalk")


async def test_review_save_this_song_is_a_reference(corpus_cfg):
    deps, kept = setup(corpus_cfg, TITLE)
    await events(deps, "save this song")
    assert kept == [(f'Liked "{TITLE}" (playing on 2026-12-01). {URL}', ["music"])]


async def test_review_that_needs_the_immediately_previous_answer(corpus_cfg):
    deps, kept = setup(corpus_cfg, None)
    first = await events(deps, "what is the sky")
    cid = payload(first, "conversation")["id"]
    await events(deps, "remember that the backup runs at 2 am", cid)
    assert said(await events(deps, "remember that", cid)).startswith("Remember what? There is no earlier answer")
    assert len(kept) == 1


async def test_review_title_quotes_and_voice_cap(corpus_cfg):
    deps, kept = setup(corpus_cfg, 'He said "hi"')
    await events(deps, "remember this song")
    assert kept[0][0] == f"Liked \"He said 'hi'\" (playing on 2026-12-01). {URL}"
    deps, kept = setup(corpus_cfg)
    long = "the backup runs at 2 am " * 10
    spoken = said([e async for e in chat.run_turn(deps, None, f"remember that {long}", voice=True)])
    assert spoken.startswith("Saved: the backup") and spoken.endswith("…") and len(spoken) < 120
    assert kept[0][0] == long.strip()
    assert said(await events(deps, f"remember that {long}")) == f"Saved: {long.strip()}"


async def test_review_local_read_back_is_capped_by_voice(corpus_cfg):
    long = "the plumber comes on Friday " * 8
    sentence = f"make a note {long.strip()}"
    deps, kept = setup(corpus_cfg, brain=local_says(kind="remember", text=long.strip(), when="", change=""))
    evts = [e async for e in chat.run_turn(replace(deps, jev=FakeJev(None)), None, sentence, voice=True)]
    assert said(evts).startswith("Remember: the plumber") and "…" in said(evts) and len(said(evts)) < 200 and kept == []


async def test_the_last_playlist_is_remembered_after_stop(corpus_cfg):
    deps, kept = setup(corpus_cfg, None, played={"title": TITLE, "url": URL})
    await events(deps, "remember last playlist")
    assert kept == [(f'Liked "{TITLE}" (playing on 2026-12-01). {URL}', ["music"])]


async def test_the_last_playlist_with_nothing_ever_played_asks(corpus_cfg):
    deps, kept = setup(corpus_cfg, None)
    assert said(await events(deps, "remember the last playlist")).startswith("Nothing has played yet")
    assert kept == []


@pytest.mark.parametrize("sentence", ["remember that last playlist.", "remember the last playlist!"])
async def test_trailing_punctuation_after_the_last_reference_still_resolves(corpus_cfg, sentence):
    deps, kept = setup(corpus_cfg, None, played={"title": TITLE, "url": URL})
    await events(deps, sentence)
    assert kept == [(f'Liked "{TITLE}" (playing on 2026-12-01). {URL}', ["music"])]


def test_trailing_punctuation_after_whats_playing_resolves():
    made = compose("what's playing.", playing={"title": TITLE, "url": URL}, last=None, today=TODAY)
    assert made.fact == f'Liked "{TITLE}" (playing on 2026-12-01). {URL}'


# -- the owner's sentences of December 2026: the words were stored instead of the playlist

@pytest.mark.parametrize("words", [
    "link to the currently played playlist", "the link to the currently played playlist into your brain",
    "the url of this song", "the playlist that's currently played", "this playlist in the AI brain.",
    "the name of the current track to your memory", "playlist that is playing now to the AI brain",
    "this playlist to my favorites",
])
def test_a_link_to_what_plays_is_the_players_item(words):
    made = compose(words, playing={"title": TITLE, "url": URL}, last=None, today=TODAY)
    assert (made.fact, made.tags) == (f'Liked "{TITLE}" (playing on 2026-12-01). {URL}', ["music"])


def test_a_link_to_what_plays_with_nothing_playing_asks():
    made = compose("link to the currently played playlist", playing=None, last=None, today=TODAY)
    assert made.fact is None and made.ask.startswith("Nothing is playing right now")


@pytest.mark.parametrize("words", ["link to the playlist", "the name of the song", "the url"])
def test_words_that_only_point_at_something_are_never_a_fact(words):
    made = compose(words, playing={"title": TITLE, "url": URL}, last=None, today=TODAY)
    assert made.fact is None and made.ask.startswith('What about "')


@pytest.mark.parametrize("words", ["link to the wiki is on the fridge", "this song is played at every wedding",
                                   "I moved my notes into my brain"])
def test_facts_with_those_words_are_still_stored_as_said(words):
    assert compose(words, playing={"title": TITLE, "url": URL}, last=None, today=TODAY).fact == words


@pytest.mark.parametrize("sentence", ["save this playlist to my favorites", "Add this song to my favourites.",
                                      "save this playlist into your brain", "nova, save this song in memory"])
async def test_saving_what_plays_to_the_favorites_or_the_brain(corpus_cfg, sentence):
    deps, kept = setup(corpus_cfg, TITLE)
    await events(deps, sentence)
    assert kept == [(f'Liked "{TITLE}" (playing on 2026-12-01). {URL}', ["music"])]


@pytest.mark.parametrize("sentence", ["add this song", "add this to my favorites list of films", "add this task to my backlog"])
def test_other_adding_is_not_a_remember(sentence):
    assert chat.route(sentence)[0] == "chat"


# -- the owner's sentences of 2026-12-19, with "Road To Nowhere" playing: asked "What about …?" or stored the words

ROAD = "Road To Nowhere ↟ - An Indie/Folk/Alternative Playlist"
ROAD_FACT = f'Liked "{ROAD}" (playing on 2026-12-01). {URL}'


@pytest.mark.parametrize("sentence,jev_text", [
    ("Save that playlist URL into the brain", "playlist URL"),
    ("safe this currently played playlist into your brain", "this currently played playlist"),
    ("Save the currently played playlist in your brain.", "playlist"),
    ("Save this road to nowhere playlist in your brain.", "road to nowhere playlist"),
    ("store that Road to Nowhere playlist for me", "Road to Nowhere playlist"),
])
async def test_a_sorted_sentence_about_what_plays_saves_the_players_item(corpus_cfg, sentence, jev_text):
    from test_commands import jev_says
    deps, kept = setup(corpus_cfg, ROAD)
    deps = replace(deps, jev=FakeJev(jev_says(sentence, "remember", text=jev_text)))
    evts = await events(deps, sentence)
    assert kept == [(ROAD_FACT, ["music"])] and said(evts) == f"Saved: {ROAD_FACT}"


async def test_this_playlist_url_is_the_players_item(corpus_cfg):
    deps, kept = setup(corpus_cfg, ROAD)
    evts = await events(deps, "remember this playlist URL in your brain.")
    assert kept == [(ROAD_FACT, ["music"])] and said(evts) == f"Saved: {ROAD_FACT}"


@pytest.mark.parametrize("sentence,jev_text,stored", [
    # a fact about something else, or about the music, is still stored as said
    ("please keep in your notes that the road to Vienna is closed", "the road to Vienna is closed", None),
    ("make a note that this playlist is too slow for running", "this playlist is too slow for running", None),
    ("write down the garage code 4411", "the garage code 4411", None),
])
async def test_a_sorted_fact_is_still_stored_as_said(corpus_cfg, sentence, jev_text, stored):
    from test_commands import jev_says
    deps, kept = setup(corpus_cfg, ROAD)
    deps = replace(deps, jev=FakeJev(jev_says(sentence, "remember", text=jev_text)))
    await events(deps, sentence)
    assert kept == [(jev_text, [])]


@pytest.mark.parametrize("sentence,jev_text", [
    ("Save that playlist URL into the brain", "playlist URL"),
    ("Save this road to nowhere playlist in your brain.", "road to nowhere playlist"),
])
async def test_a_sorted_sentence_about_what_plays_with_nothing_playing_never_stores_the_words(corpus_cfg, sentence, jev_text):
    from test_commands import jev_says
    deps, kept = setup(corpus_cfg, None, played={"title": ROAD, "url": URL})  # it played earlier and has stopped
    deps = replace(deps, jev=FakeJev(jev_says(sentence, "remember", text=jev_text)))
    evts = await events(deps, sentence)
    assert kept == [] and said(evts).startswith("Nothing is playing right now")
