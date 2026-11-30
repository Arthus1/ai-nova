"""The whole vault is searchable on request; the graph and the default chat stay on AI Brain."""
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from conftest import write
from nova.api import create_app
from nova.chat import run_turn
from nova.config import load_config
from nova.index import Index
from nova.net import Outbound
from nova.preflight import known_question_checks
from nova.sources import vault_notes
from nova.store import open_db

from test_api import ApiShelf, parse_sse
from test_chat import FakeBrain, make_deps

DRAWING = """---
excalidraw-plugin: parsed
tags: [excalidraw]
---
==⚠  Switch to EXCALIDRAW VIEW ⚠==

# Text Elements
digital clock wiring ^LBnhiqQn

%%
# Drawing
```json
{"type": "excalidraw", "elements": [{"type": "rectangle", "strokeColor": "#1e1e1e"}]}
```
%%
"""


@pytest.fixture
def wide(cfg):
    root = cfg.vault_dir
    write(root / "Daily Notes" / "October 2nd, 2026.md",
          "# Daily Goals\n- Flat hunt: studio near the park, check the listing on Friday\n")
    write(root / "Backlog.md", "Backlog: replace the garden hose before winter.\n")
    write(root / "Excalidraw" / "clock.md", DRAWING)
    write(root / "Work" / "Meetings" / "standup.md", "Work standup about the garden hose budget.\n")
    write(root / ".trash" / "old.md", "trashed garden hose note\n")
    return replace(cfg, vault_whole=True, vault_exclude=("Work", "Private"))


def ids(hits):
    return [h.node_id for h in hits]


def test_config_reads_whole_and_exclude(tmp_path):
    assert (load_config(tmp_path / "none.toml").vault_whole, load_config(tmp_path / "none.toml").vault_exclude) \
        == (False, ())
    f = tmp_path / "nova.toml"
    f.write_text('[vault]\nwhole = true\nexclude = ["Work", "Private/"]\n')
    cfg = load_config(f)
    assert cfg.vault_whole is True and cfg.vault_exclude == ("Work", "Private")


def test_the_whole_vault_is_scanned_except_excluded_and_hidden_folders(wide):
    notes = {n.path: n for n in vault_notes(wide)[0]}
    assert {"Daily Notes/October 2nd, 2026.md", "Backlog.md", "Excalidraw/clock.md",
            "AI Brain/Repos/alpha.md"} <= set(notes)
    assert not [p for p in notes if p.startswith(("Work/", "Private/", ".trash/")) or "/.obsidian/" in p]
    # AI Brain notes come first, so a title shared with a vault note links to the brain note
    assert list(notes)[0].startswith("AI Brain/")
    # a drawing contributes its text, not its JSON
    assert "digital clock wiring" in notes["Excalidraw/clock.md"].body
    assert "strokeColor" not in notes["Excalidraw/clock.md"].body


def test_exclude_applies_inside_ai_brain_too(wide):
    write(wide.vault_dir / "AI Brain" / "Private" / "x.md", "private brain note\n")
    paths = {n.path for n in vault_notes(replace(wide, vault_exclude=("AI Brain/Private",)))[0]}
    assert "AI Brain/Private/x.md" not in paths and "AI Brain/Repos/alpha.md" in paths


def test_without_whole_only_ai_brain_is_scanned(wide):
    paths = {n.path for n in vault_notes(replace(wide, vault_whole=False))[0]}
    assert paths and all(p.startswith("AI Brain/") for p in paths)


def test_the_graph_shows_ai_brain_only(wide):
    idx = Index(open_db(wide.db_path), wide)
    idx.refresh()
    graph = idx.graph()
    titles = {n["title"] for n in graph["nodes"] if n["kind"] == "note"}
    assert "alpha" in titles and "Backlog" not in titles and "October 2nd, 2026" not in titles
    shown = {n["id"] for n in graph["nodes"]}
    assert all(l["source"] in shown and l["target"] in shown for l in graph["links"])
    assert graph["vault"] == {"notes": 3, "excluded": ["Work", "Private"]}


def test_search_scope(wide):
    idx = Index(open_db(wide.db_path), wide)
    idx.refresh()
    assert ids(idx.search("when do I replace the garden hose?")) == []
    wide_hits = ids(idx.search("when do I replace the garden hose?", scope="vault"))
    assert wide_hits[0] == "note:Backlog.md"
    assert not [i for i in wide_hits if "Work/" in i]
    assert ids(idx.search("flat hunt studio", scope="vault")) == ["note:Daily Notes/October 2nd, 2026.md"]
    # the brain scope still finds brain notes
    assert "note:AI Brain/Repos/alpha.md" in ids(idx.search("what is the alpha web app repo?"))


def test_a_vault_note_is_not_a_neighbour_in_the_graph(wide):
    write(wide.vault_dir / "Backlog.md", "Backlog: replace the garden hose. See [[alpha]].\n")
    idx = Index(open_db(wide.db_path), wide)
    idx.refresh()
    neighbours = {n["id"] for n in idx.node("note:AI Brain/Repos/alpha.md")["neighbours"]}
    assert "note:Backlog.md" not in neighbours


def test_source_counts_match_the_graph(wide):
    idx = Index(open_db(wide.db_path), wide)
    idx.refresh()
    graph = idx.graph()
    counts = idx.source_counts()
    assert counts["notes"] == sum(1 for n in graph["nodes"] if n["kind"] == "note")
    assert counts["vault_notes"] == graph["vault"]["notes"]


async def test_the_chat_searches_the_vault_only_when_asked(wide):
    deps = make_deps(wide, FakeBrain())
    [event async for event in run_turn(deps, None, "when do I replace the garden hose?")]
    [event async for event in run_turn(deps, None, "when do I replace the garden hose?", scope="vault")]
    first, second = deps.shelf.brain.calls[0][0][-1]["content"], deps.shelf.brain.calls[1][0][-1]["content"]
    assert 'Note "Backlog"' not in first
    assert 'Note "Backlog":' in second


def test_the_chat_api_takes_a_scope(wide):
    brain = FakeBrain()
    app = create_app(wide, shelf=ApiShelf(brain), outbound=Outbound())
    with TestClient(app, base_url="http://127.0.0.1:4700") as client:
        body = client.post("/api/chat", json={"text": "when do I replace the garden hose?", "scope": "vault"}).text
        sources = next(d for n, d in parse_sse(body) if n == "sources")
        assert sources["scope"] == "vault"
        assert client.post("/api/chat", json={"text": "hi", "scope": "everything"}).status_code == 400
        assert client.get("/api/graph").json()["vault"]["notes"] == 3


def test_known_questions_can_ask_the_whole_vault(wide):
    idx = Index(open_db(wide.db_path), wide)
    idx.refresh()
    checks = known_question_checks((("flat hunt studio", ("Daily Notes/October 2nd, 2026.md",), "vault"),),
                                   idx.search)
    assert checks[0].status == "pass"


def test_hidden_source_folders_inside_ai_brain_stay_indexed(wide):
    write(wide.vault_dir / "AI Brain" / ".raw" / "source.md", "an ingested source\n")
    paths = {n.path for n in vault_notes(wide)[0]}
    assert "AI Brain/.raw/source.md" in paths and "AI Brain/.obsidian/x.md" not in paths


def test_the_vault_graph_shows_every_note_and_link(wide):
    write(wide.vault_dir / "Backlog.md", "Backlog: replace the garden hose. See [[alpha]].\n")
    idx = Index(open_db(wide.db_path), wide)
    idx.refresh()
    graph = idx.graph(scope="vault")
    titles = {n["title"] for n in graph["nodes"] if n["kind"] == "note"}
    assert {"alpha", "Backlog", "October 2nd, 2026"} <= titles
    assert {"source": "note:Backlog.md", "target": "note:AI Brain/Repos/alpha.md"} in graph["links"]
    assert not [t for t in titles if "standup" in t]  # Work is never read


def test_the_graph_api_takes_a_scope(wide):
    app = create_app(wide, shelf=ApiShelf(FakeBrain()), outbound=Outbound())
    with TestClient(app, base_url="http://127.0.0.1:4700") as client:
        brain = client.get("/api/graph").json()
        vault = client.get("/api/graph?scope=vault").json()
        assert len(vault["nodes"]) == len(brain["nodes"]) + 3
        assert client.get("/api/graph?scope=all").status_code == 400
