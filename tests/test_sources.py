import os
import sqlite3

from nova.sources import build_graph, scan_facts, scan_notes, scan_skills

from conftest import write


def ids(nodes):
    return {n.id for n in nodes}


def by_id(nodes):
    return {n.id: n for n in nodes}


def link_set(links):
    return {(link.source, link.target) for link in links}


def test_notes_scope(vault):
    nodes, _links, warnings = scan_notes(vault, ["AI Brain"], 700)
    assert ids(nodes) == {
        "note:AI Brain/Repos/alpha.md",
        "note:AI Brain/Decisions/beta.md",
        "note:AI Brain/loose.md",
    }
    assert warnings == []


def test_note_groups_and_links(vault):
    nodes, links, _ = scan_notes(vault, ["AI Brain"], 700)
    n = by_id(nodes)
    assert n["note:AI Brain/Repos/alpha.md"].group == "ai-repo-profile"
    assert n["note:AI Brain/Repos/alpha.md"].title == "alpha"
    assert n["note:AI Brain/loose.md"].group == "AI Brain"
    assert link_set(links) == {
        ("note:AI Brain/Repos/alpha.md", "note:AI Brain/Decisions/beta.md"),
        ("note:AI Brain/Decisions/beta.md", "note:AI Brain/Repos/alpha.md"),
    }


def test_note_excerpt_drops_frontmatter_and_is_cut(vault):
    write(vault / "AI Brain" / "long.md", "---\ndoctype: x\n---\n" + "word " * 500)
    nodes, _, _ = scan_notes(vault, ["AI Brain"], 700)
    long = by_id(nodes)["note:AI Brain/long.md"]
    assert "doctype" not in long.excerpt
    assert len(long.excerpt) <= 700
    assert len(long.body) > 700


def test_no_vault_configured_means_no_notes():
    assert scan_notes(None, ["AI Brain"], 700) == ([], [], [])


def test_facts_filtering_and_groups(facts_db):
    nodes, tagged, warnings = scan_facts(facts_db, 700)
    n = by_id(nodes)
    assert set(n) == {"fact:f1", "fact:f4"}
    assert n["fact:f1"].group == "tool"
    assert n["fact:f4"].group == "fact"
    assert n["fact:f1"].title == "The alpha repo builds with run-pod.sh and needs a rebuild af"
    assert dict(tagged)["fact:f1"] == ["tool", "alpha"]
    assert warnings == []


def test_fact_links(cfg):
    _nodes, links, _ = build_graph(cfg)
    assert ("fact:f1", "note:AI Brain/Repos/alpha.md") in link_set(links)
    assert ("fact:f1", "hub:tool") in link_set(links)
    assert ("fact:f4", "hub:fact") in link_set(links)


def test_skills(skills):
    nodes, warnings = scan_skills(skills)
    n = by_id(nodes)
    assert set(n) == {"skill:graft", "skill:plain"}
    assert n["skill:graft"].group == "dev-tools"
    assert n["skill:plain"].group == "skills"
    assert n["skill:graft"].excerpt == "Live code navigation with the graft CLI."
    assert "SECRET BODY" not in n["skill:graft"].body
    assert warnings == []


def test_graph_has_hubs_and_every_link_resolves(cfg):
    nodes, links, _ = build_graph(cfg)
    n = by_id(nodes)
    assert n["hub:tool"].kind == "hub"
    assert ("skill:graft", "hub:dev-tools") in link_set(links)
    for source, target in link_set(links):
        assert source in n and target in n


def test_bad_note_does_not_stop_scan(vault):
    brain = vault / "AI Brain"
    (brain / "empty.md").write_text("")
    (brain / "binary.md").write_bytes(b"\xff\xfe\x00bad")
    write(brain / "broken.md", "---\n: : :\n---\nbody survives\n")
    nodes, _links, warnings = scan_notes(vault, ["AI Brain"], 700)
    n = by_id(nodes)
    assert "note:AI Brain/empty.md" in n
    assert n["note:AI Brain/broken.md"].excerpt == "body survives"
    assert "note:AI Brain/binary.md" not in n
    assert "note:AI Brain/Repos/alpha.md" in n
    assert len(warnings) == 1 and "binary.md" in warnings[0]


def test_missing_facts_db(tmp_path):
    nodes, tagged, warnings = scan_facts(tmp_path / "nope.db", 700)
    assert nodes == [] and tagged == []
    assert len(warnings) == 1 and "nope.db" in warnings[0]


def test_facts_db_without_the_table(tmp_path):
    path = tmp_path / "other.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE t(x)")
    con.commit()
    con.close()
    nodes, _tagged, warnings = scan_facts(path, 700)
    assert nodes == [] and len(warnings) == 1


def test_facts_db_opened_read_only(tmp_path):
    from conftest import FACTS_SCHEMA, add_fact_row
    facts_db = tmp_path / "ro" / "facts.db"
    facts_db.parent.mkdir()
    con = sqlite3.connect(facts_db)
    con.executescript(FACTS_SCHEMA)
    con.close()
    add_fact_row(facts_db, "f1", "The alpha repo builds with run-pod.sh.", ["tool", "alpha"])
    add_fact_row(facts_db, "f4", "Something odd happened on Tuesday.", ["weird"])
    before = facts_db.read_bytes()
    os.chmod(facts_db, 0o444)
    os.chmod(facts_db.parent, 0o555)
    try:
        nodes, _, warnings = scan_facts(facts_db, 700)
    finally:
        os.chmod(facts_db.parent, 0o755)
    assert len(nodes) == 2 and warnings == []
    assert facts_db.read_bytes() == before
    assert sorted(p.name for p in facts_db.parent.iterdir()) == ["facts.db"]


def test_note_excerpt_reads_as_plain_text(vault):
    write(vault / "AI Brain" / "styled.md",
          "# Heading\n\n> [!note] Research only\n> No code.\n\n"
          "See [[beta|the beta note]], [[alpha#Purpose]] and [a link](https://example.com), **bold** `MEMORY_BUDGET_CHARS`.\n\n"
          "| A | B |\n|---|:--|\n| 1 | 2 |\n")
    nodes, links, _ = scan_notes(vault, ["AI Brain"], 700)
    styled = by_id(nodes)["note:AI Brain/styled.md"]
    assert styled.excerpt == (
        "Heading Research only No code. See the beta note, alpha and a link, bold MEMORY_BUDGET_CHARS. A B 1 2")
    # the searchable body and the links still come from the raw text
    assert "[[beta|the beta note]]" in styled.body
    assert ("note:AI Brain/styled.md", "note:AI Brain/Decisions/beta.md") in link_set(links)
