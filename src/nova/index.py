"""The derived index: the graph of what NOVA knows, and search over it.

Everything here can be deleted and rebuilt from the sources at any time.
"""

from __future__ import annotations

import math
import re
import sqlite3
import time
from dataclasses import dataclass
from urllib.parse import quote

from .config import Config
from .sources import (
    Link,
    Node,
    build_graph,
    facts_path,
    fact_links,
    fact_node,
    hub_node,
    scan_facts,
    vault_notes,
    scan_skills,
    source_signature,
)

# A fact NOVA just stored is shown at once, before the source database is read
# again. If it never shows up in the source it is dropped after this long.
PENDING_SECONDS = 600


# Hits scoring below this are not good enough to answer from; a question with no
# hit at or above it is treated as small talk. Tuned on tests/fixtures/utterances.json.
MIN_SCORE = 1.0
TITLE_WEIGHT = 5.0
BODY_WEIGHT = 1.0
QUESTION_CHARS = 400

# A note must cover at least this share of the words the best note covers.
COVERAGE = 0.6
CANDIDATES = 60
# A word found in this many notes, or in this share of the index, is too common to
# decide what the question is about. "file" and "vault" are in hundreds of notes;
# they must not hide the note that holds the rare words.
COMMON_TERM_NOTES = 20
COMMON_TERM_SHARE = 0.05

STOP_WORDS = frozenset(
    """
    a about after all also am an and any are as at be been but by can could did do does
    for from had has have he her him his how if in into is it its me my no not of on one
    or our she so some than that the their them then there these they this to up us was
    we were what when where which who why will with would you your
    hello hi hey good morning afternoon evening night thanks thank please ok okay yes
    bye lol nice
    difference differences different differ differs between compare compared comparing comparison versus vs
    tell know help explain describe show give find say said think want use used using get
    got make made go doing done let like just really should may might must im ive dont
    """.split()
)

_WORD = re.compile(r"[^\W_]+")


# "Nova, …", "hey nova …", "…, nova?" and a bare "hi nova" address the assistant; any other "nova" is a topic
_VOCATIVE = re.compile(
    r"^\s*(?:(?:hey|hi|hello|ok|okay)\s+)?nova\s*[,:!.]|,\s*nova\s*[?!.]*\s*$|^\s*(?:hey|hi|hello)\s+nova\s*[?!.]*\s*$",
    re.IGNORECASE)


def query_terms(question: str) -> list[str]:
    """The meaningful words of a question: lower-cased, de-duplicated, stop words removed."""
    words: list[str] = []
    question = _VOCATIVE.sub(" ", question[:QUESTION_CHARS])
    for word in _WORD.findall(question.lower()):
        if len(word) >= 2 and word not in STOP_WORDS and word not in words:
            words.append(word)
    return words


def fts_query(question: str) -> str | None:
    """Turn a question into an FTS5 query that matches ANY of its meaningful words.

    Each word is quoted, so nothing the reader types can act as FTS syntax.
    """
    words = query_terms(question)
    if not words:
        return None
    return " OR ".join(f'"{word}"' for word in words)


def best_passage(body: str, terms: list[str], chars: int) -> str:
    """The stretch of `body`, at most `chars` long, that covers the most question words.

    A long note is not answered by its first paragraph, so the model gets the part
    that is about the question.
    """
    if len(body) <= chars:
        return body
    low = body.lower()
    # crude stems, so "decide" also finds "decided" and "decision"
    stems = [term[: max(4, len(term) - 2)] for term in terms]
    room = chars - 4  # for the ellipses
    best_start, best_score = 0, -1
    for start in range(0, len(low) - room + 1, max(1, room // 4)):
        window = low[start : start + room]
        score = sum(10 + min(window.count(stem), 5) for stem in stems if stem in window)
        if score > best_score:
            best_start, best_score = start, score
    start = best_start
    if start > 0:
        space = body.find(" ", start, start + 40)
        if space != -1:
            start = space + 1
    end = start + room
    passage = body[start:end].strip()
    return ("… " if start > 0 else "") + passage + (" …" if end < len(body) else "")


@dataclass(frozen=True)
class Hit:
    node_id: str
    kind: str
    title: str
    excerpt: str
    score: float
    path: str = ""


class Index:
    def __init__(self, db: sqlite3.Connection, cfg: Config):
        self.db = db
        self.cfg = cfg
        self._signature: tuple | None = None

    # -- building ---------------------------------------------------------

    def _put_node(self, node: Node) -> None:
        self.db.execute(
            "INSERT INTO nodes(id, kind, grp, title, excerpt, path, fingerprint) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET kind=excluded.kind, "
            "grp=excluded.grp, title=excluded.title, excerpt=excluded.excerpt, "
            "path=excluded.path, fingerprint=excluded.fingerprint",
            (node.id, node.kind, node.group, node.title, node.excerpt, node.path,
             node.fingerprint),
        )
        self.db.execute("DELETE FROM nodes_fts WHERE node_id = ?", (node.id,))
        if node.kind != "hub":
            self.db.execute(
                "INSERT INTO nodes_fts(title, body, node_id) VALUES (?,?,?)",
                (node.title, node.body, node.id),
            )

    def _drop_node(self, node_id: str) -> None:
        self.db.execute("DELETE FROM nodes WHERE id = ?", (node_id,))
        self.db.execute("DELETE FROM nodes_fts WHERE node_id = ?", (node_id,))
        self.db.execute("DELETE FROM links WHERE source = ? OR target = ?", (node_id, node_id))

    def refresh(self) -> dict:
        nodes, links, warnings = build_graph(self.cfg)
        wanted = {node.id: node for node in nodes}
        existing = {
            row["id"]: row["fingerprint"]
            for row in self.db.execute("SELECT id, fingerprint FROM nodes")
        }

        now = time.time()
        pending = {
            node_id
            for node_id, fingerprint in existing.items()
            if fingerprint.startswith("pending:")
            and node_id not in wanted
            and now - float(fingerprint.split(":", 1)[1]) < PENDING_SECONDS
        }
        protected = set(pending)
        for node_id in pending:
            protected.update(
                row["target"]
                for row in self.db.execute("SELECT target FROM links WHERE source = ?", (node_id,))
            )

        added = updated = removed = 0
        for node_id in existing:
            if node_id not in wanted and node_id not in protected:
                self._drop_node(node_id)
                removed += 1
        for node in nodes:
            if node.id not in existing:
                self._put_node(node)
                added += 1
            elif existing[node.id] != node.fingerprint:
                self._put_node(node)
                updated += 1

        present = set(wanted) | protected
        if pending:
            marks = ",".join("?" * len(pending))
            self.db.execute(f"DELETE FROM links WHERE source NOT IN ({marks})", tuple(pending))
        else:
            self.db.execute("DELETE FROM links")
        self.db.executemany(
            "INSERT OR IGNORE INTO links(source, target) VALUES (?,?)",
            [(l.source, l.target) for l in links if l.source in present and l.target in present],
        )
        self.db.commit()
        self._signature = source_signature(self.cfg)
        return {
            "nodes": self.db.execute("SELECT count(*) FROM nodes").fetchone()[0],
            "links": self.db.execute("SELECT count(*) FROM links").fetchone()[0],
            "added": added,
            "updated": updated,
            "removed": removed,
            "warnings": warnings,
        }

    def stale(self) -> bool:
        return self._signature is None or self._signature != source_signature(self.cfg)

    def add_fact(self, fact_id: str, content: str, tags: list[str]) -> dict:
        """Show a fact that was just stored, without waiting for the next refresh."""
        node = fact_node(fact_id, content, tags, f"pending:{time.time()}", self.cfg.excerpt_chars)
        outside = self._outside()
        notes = {
            row["title"].lower(): row["id"]
            for row in self.db.execute("SELECT id, title FROM nodes WHERE kind = 'note'")
            if row["id"] not in outside
        }
        links: list[Link] = fact_links(node.id, node.group, tags, notes)
        if self.db.execute("SELECT 1 FROM nodes WHERE id = ?", (f"hub:{node.group}",)).fetchone() is None:
            self._put_node(hub_node(node.group))
        self._put_node(node)
        self.db.executemany(
            "INSERT OR IGNORE INTO links(source, target) VALUES (?,?)",
            [(l.source, l.target) for l in links],
        )
        self.db.commit()
        return {
            "id": node.id,
            "kind": node.kind,
            "group": node.group,
            "title": node.title,
            "degree": len(links),
            "links": [{"source": l.source, "target": l.target} for l in links],
        }

    def remove(self, node_id: str) -> None:
        self._drop_node(node_id)
        self.db.commit()

    # -- reading ----------------------------------------------------------

    def _outside(self) -> set[str]:
        """Notes outside AI Brain (vault_include): searchable with scope "vault", never in the graph."""
        return {row["id"] for row in self.db.execute("SELECT id, path FROM nodes WHERE kind = 'note'")
                if not self.cfg.in_brain(row["path"])}

    def graph(self, scope: str = "brain") -> dict:
        """`scope` "brain": AI Brain notes, facts and skills. "vault": every indexed note and link too."""
        outside = self._outside() if scope == "brain" else set()
        links = [
            {"source": row["source"], "target": row["target"]}
            for row in self.db.execute("SELECT source, target FROM links")
            if row["source"] not in outside and row["target"] not in outside
        ]
        degree: dict[str, int] = {}
        for link in links:
            degree[link["source"]] = degree.get(link["source"], 0) + 1
            degree[link["target"]] = degree.get(link["target"], 0) + 1
        nodes = []
        counts: dict[str, int] = {}
        for row in self.db.execute("SELECT id, kind, grp, title FROM nodes ORDER BY id"):
            if row["id"] in outside:
                continue
            nodes.append({
                "id": row["id"],
                "kind": row["kind"],
                "group": row["grp"],
                "title": row["title"],
                "degree": degree.get(row["id"], 0),
            })
            if row["kind"] != "hub":
                counts[row["grp"]] = counts.get(row["grp"], 0) + 1
        return {"nodes": nodes, "links": links, "counts": counts,
                "vault": {"notes": len(self._outside()), "excluded": list(self.cfg.vault_exclude)}}

    def node(self, node_id: str) -> dict | None:
        row = self.db.execute("SELECT * FROM nodes WHERE id = ?", (node_id,)).fetchone()
        if row is None:
            return None
        neighbours = self.db.execute(
            "SELECT DISTINCT n.id, n.title, n.kind FROM links l "
            "JOIN nodes n ON n.id = CASE WHEN l.source = :id THEN l.target ELSE l.source END "
            "WHERE (l.source = :id OR l.target = :id) AND n.kind != 'hub' ORDER BY n.title",
            {"id": node_id},
        ).fetchall()
        outside = self._outside()
        if node_id not in outside:  # an AI Brain note's neighbours are AI Brain's, as in the graph
            neighbours = [n for n in neighbours if n["id"] not in outside]
        body_row = self.db.execute(
            "SELECT body FROM nodes_fts WHERE node_id = ?", (node_id,)).fetchone()
        return {
            "id": row["id"],
            "kind": row["kind"],
            "group": row["grp"],
            "title": row["title"],
            "excerpt": row["excerpt"],
            "body": body_row["body"] if body_row else row["excerpt"],
            "path": row["path"],
            "open_url": self._open_url(row["path"]),
            "degree": len(neighbours),
            "neighbours": [dict(n) for n in neighbours],
        }

    def _relevant(self, terms: list[str], hidden: set[str] = frozenset()) -> set[str]:
        """Which nodes cover enough of the question's words to count as on topic.

        BM25 alone rewards one rare incidental word ("today", "joke"), which turns
        small talk into a search. So: count the distinct words each node covers.
        A word that is in a large share of the index ("file", "vault") does not
        count toward that bar, or it hides the note that holds the rare words.
        """
        covered: dict[str, int] = {}
        in_title: set[str] = set()
        per_term: dict[str, list[str]] = {}
        for term in terms:
            ids = [row[0] for row in self.db.execute(
                "SELECT node_id FROM nodes_fts WHERE nodes_fts MATCH ?", (f'"{term}"',)) if row[0] not in hidden]
            if not ids:
                continue
            per_term[term] = ids
            for node_id in ids:
                covered[node_id] = covered.get(node_id, 0) + 1
            in_title.update(row[0] for row in self.db.execute(
                "SELECT node_id FROM nodes_fts WHERE nodes_fts MATCH ?", (f'title : "{term}"',))
                if row[0] not in hidden)
        if not covered:
            return set()
        total = self.db.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        common_at = max(COMMON_TERM_NOTES, math.ceil(total * COMMON_TERM_SHARE))
        distinctive = [term for term, ids in per_term.items() if len(ids) < common_at]
        if distinctive and len(distinctive) < len(per_term):
            covered = {}
            in_title = set()
            for term in distinctive:
                for node_id in per_term[term]:
                    covered[node_id] = covered.get(node_id, 0) + 1
                in_title.update(row[0] for row in self.db.execute(
                    "SELECT node_id FROM nodes_fts WHERE nodes_fts MATCH ?", (f'title : "{term}"',))
                    if row[0] not in hidden)
            known_terms = len(distinctive)
        else:
            known_terms = len(per_term)
        if known_terms <= 1:
            return set(covered)
        # a cache or index note mentions everything, so it must not set the bar
        catch_all = {
            row["id"] for row in self.db.execute("SELECT id, path FROM nodes WHERE kind = 'note'")
            if row["path"].rsplit("/", 1)[-1] in self.cfg.vault_navigation
        }
        best = max((n for node_id, n in covered.items() if node_id not in catch_all), default=0)
        if best == 0:
            best = max(covered.values())
        if best == 1:
            # no node covers two words: only a title match says "this is about that"
            return in_title
        need = max(2, math.ceil(COVERAGE * best))
        return {node_id for node_id, count in covered.items() if count >= need}

    def _titles(self, hidden: set[str] = frozenset()) -> list[tuple[str, list[str]]]:
        return [(row["id"], query_terms(row["title"]))
                for row in self.db.execute("SELECT id, title FROM nodes WHERE kind IN ('note', 'skill')")
                if row["id"] not in hidden]

    def _known(self, term: str, hidden: set[str] = frozenset()) -> bool:
        return any(row[0] not in hidden for row in
                   self.db.execute("SELECT node_id FROM nodes_fts WHERE nodes_fts MATCH ?", (f'"{term}"',)))

    def _split(self, term: str, titles: list[tuple[str, list[str]]]) -> list[str] | None:
        """A word run together from two title words ("homeassistant" → home + assistant), or None."""
        vocabulary = {w for _, words in titles for w in words}
        for cut in range(2, len(term) - 1):
            left, right = term[:cut], term[cut:]
            if left in vocabulary and right in vocabulary:
                return [left, right]
        return None

    def _named(self, terms: list[str], prefixes: list[list[str]] = (),
               titles: list[tuple[str, list[str]]] | None = None) -> list[str]:
        """Notes and skills whose whole title is in the question, longest title first.

        "What do we know about home-assistant-setup?" is about the note of that name,
        even when hundreds of short facts repeat the words more densely. A run-together word
        ("homeAssistant") names the most general note whose title starts with its parts.
        """
        titles = self._titles() if titles is None else titles
        asked = set(terms)
        named: list[tuple[int, str]] = [(len(words), node_id) for node_id, words in titles
                                        if words and set(words) <= asked]
        found = [node_id for _, node_id in sorted(named, key=lambda item: (-item[0], item[1]))]
        for parts in prefixes:
            starting = sorted((len(words), node_id) for node_id, words in titles
                              if words[:len(parts)] == parts and node_id not in found)
            if starting:
                found.append(starting[0][1])
        return found

    def search(self, question: str, k: int | None = None, scope: str = "brain") -> list[Hit]:
        """`scope` "brain": AI Brain notes, facts and skills (the graph). "vault": every indexed note too."""
        terms = query_terms(question)
        if not terms:
            return []
        limit = k or self.cfg.top_k
        hidden = self._outside() if scope == "brain" else set()
        titles = self._titles(hidden)
        expanded: list[str] = []
        prefixes: list[list[str]] = []
        for term in terms:
            parts = self._split(term, titles)
            known = self._known(term, hidden)
            # a known word is split only when a title starts with its parts ("homeassistant" is also
            # a word in "my-homeassistant-ideas", yet the question means the home-assistant notes)
            if parts and known and not any(words[:2] == parts for _, words in titles):
                parts = None
            if parts:
                prefixes.append(parts)
            for word in ([term] if known else []) + (parts or []) or [term]:
                if word not in expanded:
                    expanded.append(word)
        terms = expanded
        relevant = self._relevant(terms, hidden)
        named = self._named(terms, prefixes, titles)[:2]
        if not relevant and not named:
            return []
        # in the brain scope, notes outside AI Brain must not take the candidate places
        where, params = "", []
        if hidden:
            folders = [f.rstrip("/") for f in self.cfg.vault_include]
            where = " AND (n.kind != 'note' OR " + " OR ".join(
                "n.path = ? OR substr(n.path, 1, ?) = ?" for _ in folders) + ")"
            for f in folders:
                params += [f, len(f) + 1, f + "/"]
        rows = self.db.execute(
            "SELECT n.id, n.kind, n.title, n.path, nodes_fts.body AS body, "
            "-bm25(nodes_fts, ?, ?) AS score "
            "FROM nodes_fts JOIN nodes n ON n.id = nodes_fts.node_id "
            f"WHERE nodes_fts MATCH ?{where} ORDER BY score DESC LIMIT ?",
            (TITLE_WEIGHT, BODY_WEIGHT, " OR ".join(f'"{t}"' for t in terms), *params, CANDIDATES),
        ).fetchall()
        chosen = [
            (row["id"], row["kind"], row["title"], row["body"], row["score"], row["path"] or "")
            for row in rows
            if row["id"] in relevant and row["id"] not in named and row["score"] >= MIN_SCORE
        ]
        top = chosen[0][4] if chosen else MIN_SCORE
        first = []
        for rank, node_id in enumerate(named):
            row = self.db.execute(
                "SELECT n.id, n.kind, n.title, n.path, nodes_fts.body AS body FROM nodes n "
                "JOIN nodes_fts ON nodes_fts.node_id = n.id WHERE n.id = ?", (node_id,)).fetchone()
            if row:
                # a named note outranks everything; its score only has to say so
                first.append((row["id"], row["kind"], row["title"], row["body"],
                              top + len(named) - rank, row["path"] or ""))
        return [
            Hit(node_id, kind, title, best_passage(body, terms, self.cfg.excerpt_chars), score, path)
            for node_id, kind, title, body, score, path in (first + chosen)[:limit]
        ]

    def _open_url(self, path: str | None) -> str | None:
        """A link that opens a note in Obsidian (the vault is named after its folder)."""
        if not path or self.cfg.vault_dir is None:
            return None
        return f"obsidian://open?vault={quote(self.cfg.vault_dir.name, safe='')}&file={quote(path, safe='')}"

    def source_counts(self) -> dict:
        """Counts taken from the sources themselves, to check the index against."""
        cfg = self.cfg
        notes = vault_notes(cfg)[0]
        return {
            "notes": sum(1 for n in notes if cfg.in_brain(n.path)),
            "vault_notes": sum(1 for n in notes if not cfg.in_brain(n.path)),
            "facts": len(scan_facts(facts_path(cfg), cfg.excerpt_chars)[0]),
            "skills": len(scan_skills(cfg.skills_dir)[0]),
        }
