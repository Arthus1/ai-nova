import os
import time
from dataclasses import replace

import pytest

from nova.index import Index
from nova.store import open_db

from conftest import add_fact_row, write


@pytest.fixture
def index(cfg):
    return Index(open_db(cfg.db_path), cfg)


def test_refresh_counts(index):
    report = index.refresh()
    graph = index.graph()
    assert graph["counts"] == {
        "ai-repo-profile": 1,
        "ai-decision": 1,
        "AI Brain": 1,
        "tool": 1,
        "fact": 1,
        "dev-tools": 1,
        "skills": 1,
    }
    kinds = {n["id"]: n["kind"] for n in graph["nodes"]}
    assert kinds["hub:tool"] == "hub"
    assert report["nodes"] == len(graph["nodes"])
    assert report["added"] == len(graph["nodes"])
    assert report["warnings"] == []


def test_graph_degree_and_links(index):
    index.refresh()
    graph = index.graph()
    degree = {n["id"]: n["degree"] for n in graph["nodes"]}
    # alpha -> beta, beta -> alpha, fact f1 -> alpha
    assert degree["note:AI Brain/Repos/alpha.md"] == 3
    assert {"source": "fact:f1", "target": "hub:tool"} in graph["links"]


def test_node_detail(index):
    index.refresh()
    node = index.node("note:AI Brain/Repos/alpha.md")
    assert node["title"] == "alpha"
    assert node["path"] == "AI Brain/Repos/alpha.md"
    assert "web app repo" in node["excerpt"]
    assert {n["id"] for n in node["neighbours"]} == {
        "note:AI Brain/Decisions/beta.md",
        "fact:f1",
    }
    assert index.node("note:nope") is None


def test_refresh_removes_deleted(index, vault):
    index.refresh()
    (vault / "AI Brain" / "Decisions" / "beta.md").unlink()
    report = index.refresh()
    assert report["removed"] == 1
    assert index.node("note:AI Brain/Decisions/beta.md") is None
    assert all("beta.md" not in (link["source"] + link["target"]) for link in index.graph()["links"])


def test_refresh_updates_changed(index, vault):
    index.refresh()
    path = vault / "AI Brain" / "Repos" / "alpha.md"
    write(path, "Alpha was rewritten entirely.\n")
    os.utime(path, (time.time() + 5, time.time() + 5))
    report = index.refresh()
    assert report["updated"] == 1 and report["added"] == 0
    assert index.node("note:AI Brain/Repos/alpha.md")["excerpt"] == "Alpha was rewritten entirely."


def test_stale(index, vault, facts_db):
    assert index.stale() is True
    index.refresh()
    assert index.stale() is False
    path = vault / "AI Brain" / "loose.md"
    os.utime(path, (time.time() + 5, time.time() + 5))
    assert index.stale() is True
    index.refresh()
    assert index.stale() is False
    add_fact_row(facts_db, "f9", "A new fact.", ["learning"], "2026-11-16T12:00:00Z")
    assert index.stale() is True


def test_add_fact_is_immediately_in_graph(index):
    index.refresh()
    node = index.add_fact("abc", "The finish window is 900 ms", ["nova"])
    assert node["id"] == "fact:abc" and node["group"] == "fact"
    assert {"source": "fact:abc", "target": "hub:fact"} in node["links"]
    assert index.node("fact:abc")["excerpt"] == "The finish window is 900 ms"
    assert index.graph()["counts"]["fact"] == 2
    # not in the source yet: a refresh keeps the pending node and its links
    index.refresh()
    assert index.node("fact:abc") is not None
    assert {"source": "fact:abc", "target": "hub:fact"} in index.graph()["links"]


def test_pending_fact_expires_when_never_seen_in_source(index):
    index.refresh()
    index.add_fact("abc", "The finish window is 900 ms", ["nova"])
    index.db.execute("UPDATE nodes SET fingerprint='pending:0' WHERE id='fact:abc'")
    report = index.refresh()
    assert index.node("fact:abc") is None
    assert report["removed"] == 1


def test_pending_fact_becomes_regular_once_in_source(index, facts_db):
    index.refresh()
    index.add_fact("abc", "The finish window is 900 ms", ["nova"])
    add_fact_row(facts_db, "abc", "The finish window is 900 ms", ["nova"], "2026-11-16T12:00:00Z")
    index.refresh()
    row = index.db.execute("SELECT fingerprint FROM nodes WHERE id='fact:abc'").fetchone()
    assert row["fingerprint"] == "2026-11-16T12:00:00Z"


def test_remove(index):
    index.refresh()
    index.remove("fact:f1")
    assert index.node("fact:f1") is None
    assert all(link["source"] != "fact:f1" for link in index.graph()["links"])


def test_source_counts_match_index_after_refresh(index):
    index.refresh()
    assert index.source_counts() == {"notes": 3, "vault_notes": 0, "facts": 2, "skills": 2}


def test_missing_facts_db_still_builds(cfg, tmp_path):
    index = Index(open_db(cfg.db_path), replace(cfg, data_dir=tmp_path / "no-memory"))
    report = index.refresh()
    assert len(report["warnings"]) == 1
    assert "tool" not in index.graph()["counts"]
    assert index.graph()["counts"]["ai-repo-profile"] == 1


def test_note_detail_has_an_obsidian_link(index):
    index.refresh()
    node = index.node("note:AI Brain/Repos/alpha.md")
    assert node["open_url"] == "obsidian://open?vault=vault&file=AI%20Brain%2FRepos%2Falpha.md"
    assert index.node("fact:f1")["open_url"] is None
