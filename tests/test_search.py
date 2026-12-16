import json
from pathlib import Path

import pytest

from nova.index import Index, fts_query
from nova.store import open_db

from conftest import write

UTTERANCES = json.loads((Path(__file__).parent / "fixtures" / "utterances.json").read_text())


@pytest.fixture
def index(corpus_cfg):
    idx = Index(open_db(corpus_cfg.db_path), corpus_cfg)
    idx.refresh()
    return idx


def test_fts_query_or_join():
    assert fts_query("What did we decide about voice latency?") == '"decide" OR "voice" OR "latency"'


def test_fts_query_keeps_two_letter_words():
    query = fts_query("is HA on TV")
    assert '"ha"' in query and '"tv"' in query


@pytest.mark.parametrize("text", ["good morning", "  ", "", "?!", "a I"])
def test_fts_query_none_when_nothing_is_left(text):
    assert fts_query(text) is None


def test_fts_query_uses_only_the_first_400_characters():
    assert '"zebra"' not in fts_query("voice " * 80 + "zebra")


@pytest.mark.parametrize(
    "text",
    ['"unbalanced', "a* -b (c) NEAR d : e", 'x" OR "y', "word " * 1000, "NEAR(voice latency)", "voice AND NOT latency", "^voice", "col:voice"],
)
def test_hostile_input_is_safe(index, text):
    assert isinstance(index.search(text), list)


def test_title_outranks_body(index, corpus_cfg):
    write(corpus_cfg.vault_dir / "Notes" / "misc.md", "A note that mentions voice and latency once in passing.\n")
    index.refresh()
    hits = index.search("voice latency")
    assert [h.node_id for h in hits[:2]] == ["note:Notes/voice-latency.md", "note:Notes/misc.md"]
    assert hits[0].score > hits[1].score


@pytest.mark.parametrize("question,expected", UTTERANCES["knowledge"])
def test_knowledge_question_finds_its_note(index, question, expected):
    hits = index.search(question)
    assert hits and hits[0].node_id == expected


@pytest.mark.parametrize("line", UTTERANCES["smalltalk"])
def test_smalltalk_finds_nothing(index, line):
    assert index.search(line) == []


def test_hit_carries_title_excerpt_and_kind(index):
    hit = index.search("tuya cameras")[0]
    assert hit.kind == "note" and hit.title == "tuya-cameras"
    assert hit.excerpt.startswith("Tuya cameras need WebRTC")


def test_k_limits_results(index):
    assert len(index.search("the machine drive usb stick release", k=2)) <= 2


def test_hubs_never_returned(cfg):
    idx = Index(open_db(cfg.db_path), cfg)
    idx.refresh()
    assert all(not h.node_id.startswith("hub:") for h in idx.search("tool fact dev-tools skills"))


# -- coverage: how many of the question's words a note really covers ------

def titles(hits):
    return [h.title for h in hits]


def test_conversational_verbs_are_not_search_terms():
    assert fts_query("tell me what you know about graphify") == '"graphify"'
    assert fts_query("can you help me explain podman") == '"podman"'


def test_one_known_word_is_enough_when_the_other_is_unknown(index):
    assert titles(index.search("podman zxcvb")) == ["podman-cleanup"]


def test_notes_that_each_cover_one_incidental_word_are_dropped(index):
    # "replaced" is in wifi-adapter's body, "containers" in podman-cleanup's body; neither is about both
    assert index.search("replaced containers") == []


def test_two_topics_are_found_by_their_titles(index):
    assert set(titles(index.search("podman tuya"))) == {"podman-cleanup", "tuya-cameras"}


def test_weakly_covering_notes_are_dropped(index):
    # tuya-cameras covers five of the words; backup-drive and wifi-adapter only "usb"
    assert titles(index.search("tuya cameras need webrtc stream usb")) == ["tuya-cameras"]


def test_a_catch_all_note_does_not_set_the_bar(index, corpus_cfg):
    # hot.md mentions everything; it must not push out the note that is actually about tuya
    write(corpus_cfg.vault_dir / "Notes" / "hot.md",
          "Session cache: fixed the tuya camera tile, bought a usb stick, cleaned podman.\n")
    index.refresh()
    assert titles(index.search("tuya stick")) == ["tuya-cameras"]


def test_a_catch_all_note_can_still_be_a_source(index, corpus_cfg):
    write(corpus_cfg.vault_dir / "Notes" / "hot.md", "Last session: tuned the zebra crossing timer.\n")
    index.refresh()
    assert titles(index.search("zebra crossing")) == ["hot"]


def test_common_words_do_not_hide_the_note_with_the_rare_words(index, corpus_cfg):
    for n in range(22):
        write(corpus_cfg.vault_dir / "Notes" / f"common-{n}.md",
              "The vault file link stores information in a markdown file.\n")
    write(corpus_cfg.vault_dir / "Notes" / "Nova test report.md",
          "Capital of Poland — Warsaw (Warszawa).\n")
    index.refresh()
    hits = index.search(
        "What is the capital of poland? Also show me the link to the vault file where the information was stored")
    assert [h.title for h in hits] == ["Nova test report"]
    assert hits[0].path == "Notes/Nova test report.md"
    assert "Warsaw" in hits[0].excerpt


# -- the passage sent to the model ----------------------------------------

def test_excerpt_is_the_passage_that_covers_the_question(index, corpus_cfg):
    filler = "Background on the research method and its sources. " * 80
    write(corpus_cfg.vault_dir / "Notes" / "assistant-plan.md",
          filler + "Voice decision: push-to-talk first, a wake word only later. " + filler)
    index.refresh()
    hit = index.search("voice decision wake word")[0]
    assert hit.title == "assistant-plan"
    assert "push-to-talk first" in hit.excerpt
    assert len(hit.excerpt) <= corpus_cfg.excerpt_chars
    assert hit.excerpt.startswith("… ") and hit.excerpt.endswith(" …")


def test_excerpt_of_a_short_note_is_the_whole_note(index):
    hit = index.search("backups rsync")[0]
    assert hit.excerpt == "Backups go to the external USB drive with rsync, incremental and non destructive."


def test_best_passage_matches_word_forms():
    from nova.index import best_passage

    body = "x " * 600 + "We decided on local speech." + " y" * 600
    assert "decided on local speech" in best_passage(body, ["decide", "speech"], 200)
    assert best_passage("short", ["zzz"], 200) == "short"
    assert len(best_passage(body, [], 200)) <= 200


# -- a note the question names outright ------------------------------------

def test_a_note_named_in_the_question_comes_first(index, corpus_cfg):
    # many short notes repeat the words more densely than the note that carries the name
    # (common, but not in most notes: a word in most notes is worthless to BM25 anyway)
    for i in range(20):
        write(corpus_cfg.vault_dir / "Notes" / f"kanban-child-runs-log-{i}.md",
              "kanban child runs. kanban child runs again. kanban child runs once more.\n")
    for i in range(40):
        write(corpus_cfg.vault_dir / "Notes" / f"filler-{i}.md", f"Unrelated note number {i} about gardening.\n")
    index.refresh()
    hits = index.search("What do we know about kanban-child-runs?")
    assert hits[0].title == "kanban-child-runs"
    assert len(hits) == corpus_cfg.top_k
    assert hits[0].score > hits[1].score


def test_a_named_note_is_not_duplicated(index):
    hits = index.search("tuya-cameras webrtc")
    assert [h.title for h in hits].count("tuya-cameras") == 1


def test_naming_needs_the_whole_title(index):
    # "cameras" alone does not name the note "tuya-cameras"; plain ranking applies
    assert index._named(["cameras"]) == []
    assert index._named(["tuya", "cameras", "need"]) == ["note:Notes/tuya-cameras.md"]


# -- questions the chat got wrong (2026-11-18) -----------------------------------

from nova.index import query_terms  # noqa: E402


@pytest.mark.parametrize("question, terms", [
    ("what is the difference between nova and homeAssistant", ["nova", "homeassistant"]),
    ("hey nova, what is the difference between nova and homeAssistant?", ["nova", "homeassistant"]),
    ("hi nova", []),
    ("Nova, how are runs started", ["runs", "started"]),
    ("how are runs started, nova?", ["runs", "started"]),
    ("what is nova?", ["nova"]),
    ("compare skills vs memory", ["skills", "memory"]),
])
def test_terms_keep_nova_as_a_topic_but_not_as_a_greeting(question, terms):
    assert query_terms(question) == terms


@pytest.fixture
def brain(cfg):
    notes = cfg.vault_dir / "AI Brain"
    write(notes / "Repos" / "nova.md", "---\ndoctype: ai-repo-profile\n---\n# nova\n\nNOVA owns memory, skills, "
          "schedules and Home; it runs agents and answers questions about the vault.\n")
    write(notes / "Repos" / "home-assistant-client.md", "---\ndoctype: ai-repo-profile\n---\n# home-assistant-client\n\n"
          "The Home Assistant gateway: a REST client for the house; it runs scenes and automations.\n")
    write(notes / "Learnings" / "home-assistant-tag-index.md", "---\ndoctype: ai-learning\n---\nTags used across Home Assistant.\n")
    write(notes / "Tools" / "graphify.md", "---\ndoctype: ai-tool-note\n---\n# graphify\n\nThe difference between "
          "graphify and graft: the difference is the lane. Between the two, pick one. Difference, between, again.\n")
    idx = Index(open_db(cfg.db_path), cfg)
    idx.refresh()
    return idx


def test_comparing_nova_and_home_assistant_finds_both_repo_notes(brain):
    hits = [h.node_id for h in brain.search("what is the difference between nova and homeAssistant")]
    assert set(hits[:2]) == {"note:AI Brain/Repos/nova.md", "note:AI Brain/Repos/home-assistant-client.md"}
    assert "note:AI Brain/Tools/graphify.md" not in hits


def test_a_question_about_nova_names_its_note(brain):
    assert brain.search("who owns memory now, NOVA?")[0].node_id == "note:AI Brain/Repos/nova.md"


def test_a_compound_that_is_also_a_word_still_names_its_notes(brain, cfg):
    # a title such as "jarvis-homeassistant-extension-analysis" makes "homeassistant" a known word
    write(cfg.vault_dir / "AI Brain" / "Decisions" / "jarvis-homeassistant-extension-analysis.md",
          "---\ndoctype: ai-decision\n---\nJarvis ideas for the homeassistant gateway.\n")
    brain.refresh()
    hits = [h.node_id for h in brain.search("what is the difference between nova and homeAssistant")]
    assert {"note:AI Brain/Repos/nova.md", "note:AI Brain/Repos/home-assistant-client.md"} <= set(hits[:3])
