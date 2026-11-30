"""Read the three knowledge sources into plain Node and Link values.

Nothing here writes anywhere: notes and skills are read from disk, facts from
NOVA's memory database opened read-only.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from .config import Config

FACT_GROUPS = ("tool", "error", "learning", "preference", "environment")
BOOKKEEPING_TAGS = {"consolidated", "user_model"}
FACT_TITLE_CHARS = 60
# bump when the way a note is turned into a node changes, so existing indexes rebuild it
NOTE_FORMAT = "2"

_WIKILINK = re.compile(r"\[\[([^\[\]|#]+)(?:#[^\[\]|]*)?(?:\|[^\[\]]*)?\]\]")
_WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class Node:
    id: str
    kind: str  # note | fact | skill | hub
    group: str
    title: str
    excerpt: str
    body: str
    path: str | None = None
    fingerprint: str = ""


@dataclass(frozen=True)
class Link:
    source: str
    target: str


def _collapse(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip()


_TABLE_RULE = re.compile(r"^[\s|:\-]+$")
_LINE_MARK = re.compile(r"^\s*(?:#{1,6}\s+|(?:>\s?)+)")
_CALLOUT = re.compile(r"\[![a-zA-Z]+\][+-]?\s*")
_WIKI_SHOWN = re.compile(r"\[\[(?:[^\[\]|]*\|)?([^\[\]|#]+)(?:#[^\[\]|]*)?\]\]")
_MD_LINK = re.compile(r"\[([^\[\]]+)\]\([^()\s]+\)")


def plain_text(markdown: str) -> str:
    """Markdown as a person would read it aloud: for showing, not for searching."""
    # links first: a wikilink alias uses the same "|" as a table cell
    text = _WIKI_SHOWN.sub(lambda m: m.group(1).strip(), markdown)
    text = _MD_LINK.sub(lambda m: m.group(1), text)
    lines = []
    for line in text.splitlines():
        if _TABLE_RULE.match(line) and "-" in line:
            continue
        line = _CALLOUT.sub("", _LINE_MARK.sub("", line))
        lines.append(line.replace("|", " "))
    return _collapse("\n".join(lines).replace("**", "").replace("`", ""))


def split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Return (top-level `key: value` pairs, body). Lines that do not parse are ignored."""
    if not text.startswith("---"):
        return {}, text
    lines = text.splitlines()
    try:
        end = lines.index("---", 1)
    except ValueError:
        return {}, text
    meta: dict[str, str] = {}
    key: str | None = None
    for line in lines[1:end]:
        if line[:1] in (" ", "\t"):
            # continuation of a folded or block value
            if key and not line.strip().startswith("- "):
                meta[key] = f"{meta[key]} {line.strip()}".strip()
            continue
        name, sep, value = line.partition(":")
        name = name.strip()
        if not sep or not name:
            key = None
            continue
        value = value.strip()
        if value in (">", "|", ">-", "|-"):
            value = ""
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        meta[name] = value
        key = name
    return meta, "\n".join(lines[end + 1 :])


def hub_node(group: str) -> Node:
    return Node(id=f"hub:{group}", kind="hub", group=group, title=group, excerpt="", body="")


def fact_node(fact_id: str, content: str, tags: Sequence[str], fingerprint: str,
              excerpt_chars: int) -> Node:
    text = _collapse(content)
    group = next((t for t in tags if t in FACT_GROUPS), "fact")
    return Node(
        id=f"fact:{fact_id}",
        kind="fact",
        group=group,
        title=text[:FACT_TITLE_CHARS],
        excerpt=text[:excerpt_chars],
        body=text,
        fingerprint=fingerprint,
    )


def _walk_md(root: Path, skip, all_hidden: bool) -> list[Path]:
    """`all_hidden`: skip every dot-folder (.trash, plugin caches); else only .obsidian (AI Brain keeps .raw/)."""
    files: list[Path] = []
    # os.walk does not descend into symlinked directories by default
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames
                             if not (d.startswith(".") if all_hidden else d == ".obsidian") and not skip(here / d))
        for name in sorted(filenames):
            path = here / name
            if name.endswith(".md") and not path.is_symlink() and not skip(path):
                files.append(path)
    return files


def _note_files(vault_dir: Path, include: Sequence[str], whole: bool = False,
                exclude: Sequence[str] = ()) -> list[Path]:
    """AI Brain's folders first, then (whole) every other note; hidden and excluded folders never."""
    def under(path: Path, folders: Sequence[str]) -> bool:
        rel = path.relative_to(vault_dir).as_posix()
        return any(rel == f or rel.startswith(f.rstrip("/") + "/") for f in folders)

    files: list[Path] = []
    for folder in include:
        root = vault_dir / folder
        if root.is_symlink() or not root.is_dir():
            continue
        files.extend(_walk_md(root, lambda p: under(p, exclude), all_hidden=False))
    if whole and vault_dir.is_dir():
        files.extend(_walk_md(vault_dir, lambda p: under(p, exclude) or under(p, include), all_hidden=True))
    return files


def vault_notes(cfg: Config) -> tuple[list[Node], list[Link], list[str]]:
    return scan_notes(cfg.vault_dir, cfg.vault_include, cfg.excerpt_chars,
                      whole=cfg.vault_whole, exclude=cfg.vault_exclude)


def scan_notes(vault_dir: Path | None, include: Sequence[str], excerpt_chars: int,
               whole: bool = False, exclude: Sequence[str] = ()) -> tuple[list[Node], list[Link], list[str]]:
    if vault_dir is None:
        return [], [], []
    nodes: list[Node] = []
    targets: dict[str, list[str]] = {}
    warnings: list[str] = []
    for path in _note_files(vault_dir, include, whole, exclude):
        rel = path.relative_to(vault_dir).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
            stat = path.stat()
        except (UnicodeDecodeError, OSError) as exc:
            warnings.append(f"skipped {rel}: {type(exc).__name__}")
            continue
        meta, body = split_frontmatter(text)
        if meta.get("excalidraw-plugin"):
            # a drawing: its "Text Elements" are words, the "%% # Drawing" block is JSON
            body = "\n".join(line for line in body.split("\n%%", 1)[0].splitlines()
                              if not line.startswith("==⚠"))
        collapsed = _collapse(body)
        node = Node(
            id=f"note:{rel}",
            kind="note",
            group=meta.get("doctype") or path.parent.name,
            title=path.stem,
            excerpt=plain_text(body)[:excerpt_chars],
            body=collapsed,
            path=rel,
            fingerprint=f"{NOTE_FORMAT}:{stat.st_mtime_ns}:{stat.st_size}",
        )
        nodes.append(node)
        targets[node.id] = [m.group(1).strip() for m in _WIKILINK.finditer(body)]

    by_stem: dict[str, str] = {}
    for node in nodes:
        by_stem.setdefault(node.title.lower(), node.id)
    links: list[Link] = []
    seen: set[tuple[str, str]] = set()
    for source, names in targets.items():
        for name in names:
            # [[folder/note]] resolves by its last part
            target = by_stem.get(name.rsplit("/", 1)[-1].lower())
            if target and target != source and (source, target) not in seen:
                seen.add((source, target))
                links.append(Link(source, target))
    return nodes, links, warnings


def open_facts(facts_db: Path) -> sqlite3.Connection:
    """Open a memory database strictly read-only."""
    con = sqlite3.connect(f"file:{quote(str(facts_db))}?mode=ro", uri=True, timeout=2)
    con.row_factory = sqlite3.Row
    return con


def scan_facts(facts_db: Path,
               excerpt_chars: int) -> tuple[list[Node], list[tuple[str, list[str]]], list[str]]:
    if not facts_db.is_file():
        return [], [], [f"memory database not found: {facts_db}"]
    try:
        con = open_facts(facts_db)
        try:
            rows = con.execute(
                "SELECT id, content, tags, updated_at FROM memory_conclusions"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error as exc:
        return [], [], [f"memory database unreadable ({facts_db}): {exc}"]
    nodes: list[Node] = []
    tagged: list[tuple[str, list[str]]] = []
    for row in rows:
        try:
            tags = [t for t in json.loads(row["tags"] or "[]") if isinstance(t, str)]
        except ValueError:
            tags = []
        if BOOKKEEPING_TAGS & set(tags):
            continue
        node = fact_node(row["id"], row["content"] or "", tags, row["updated_at"] or "",
                         excerpt_chars)
        nodes.append(node)
        tagged.append((node.id, tags))
    return nodes, tagged, []


def _skill_files(skills_dir: Path) -> list[Path]:
    if not skills_dir.is_dir():
        return []
    return [d / "SKILL.md" for d in sorted(skills_dir.iterdir()) if (d / "SKILL.md").is_file()]


def scan_skills(skills_dir: Path) -> tuple[list[Node], list[str]]:
    nodes: list[Node] = []
    warnings: list[str] = []
    for path in _skill_files(skills_dir):
        name = path.parent.name
        try:
            text = path.read_text(encoding="utf-8")
            stat = path.stat()
        except (UnicodeDecodeError, OSError) as exc:
            warnings.append(f"skipped skill {name}: {type(exc).__name__}")
            continue
        meta, _body = split_frontmatter(text)
        description = _collapse(meta.get("description", ""))
        nodes.append(
            Node(
                id=f"skill:{name}",
                kind="skill",
                group=meta.get("domain") or "skills",
                title=name,
                excerpt=description,
                body=description,
                fingerprint=f"{stat.st_mtime_ns}:{stat.st_size}",
            )
        )
    return nodes, warnings


def fact_links(fact_id: str, group: str, tags: Sequence[str],
               note_ids_by_stem: dict[str, str]) -> list[Link]:
    """A fact links to every note named like one of its tags, and always to its hub."""
    links = [Link(fact_id, note_ids_by_stem[t.lower()]) for t in tags
             if t.lower() in note_ids_by_stem]
    links.append(Link(fact_id, f"hub:{group}"))
    return links


def facts_path(cfg: Config) -> Path:
    """Where memory facts live: NOVA's memory.db."""
    return cfg.memory_db


def build_graph(cfg: Config) -> tuple[list[Node], list[Link], list[str]]:
    notes, links, warnings = vault_notes(cfg)
    facts, tagged, fact_warnings = scan_facts(facts_path(cfg), cfg.excerpt_chars)
    skills, skill_warnings = scan_skills(cfg.skills_dir)
    warnings = warnings + fact_warnings + skill_warnings

    by_stem: dict[str, str] = {}
    for note in notes:
        by_stem.setdefault(note.title.lower(), note.id)
    groups = {f.id: f.group for f in facts}
    hubs: dict[str, Node] = {}
    for fact_id, tags in tagged:
        group = groups[fact_id]
        hubs.setdefault(group, hub_node(group))
        links.extend(fact_links(fact_id, group, tags, by_stem))
    for skill in skills:
        hubs.setdefault(skill.group, hub_node(skill.group))
        links.append(Link(skill.id, f"hub:{skill.group}"))
    return notes + facts + skills + list(hubs.values()), links, warnings


def source_signature(cfg: Config) -> tuple:
    """A cheap fingerprint of all three sources, to tell when the index is stale."""
    note_stats = []
    if cfg.vault_dir is not None:
        for path in _note_files(cfg.vault_dir, cfg.vault_include, cfg.vault_whole, cfg.vault_exclude):
            try:
                note_stats.append((str(path), path.stat().st_mtime_ns))
            except OSError:
                continue
    skill_stats = []
    for path in _skill_files(cfg.skills_dir):
        try:
            skill_stats.append((str(path), path.stat().st_mtime_ns))
        except OSError:
            continue
    facts: tuple = ()
    if facts_path(cfg).is_file():
        try:
            con = open_facts(facts_path(cfg))
            try:
                facts = tuple(con.execute(
                    "SELECT count(*), max(updated_at) FROM memory_conclusions"
                ).fetchone())
            finally:
                con.close()
        except sqlite3.Error:
            facts = ("unreadable",)
    return (tuple(note_stats), tuple(skill_stats), facts)
