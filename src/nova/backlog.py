"""The user's someday/maybe list: `Backlog.md` at the vault root, a plain Markdown file that Obsidian
and NOVA can both edit. "Down" moves an item one place, and "add to today" never splits a task from its
indented notes. Every write checks the version that was read, so an edit made in
Obsidian in between is never overwritten.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path

import yaml

BACKLOG_FILE = "Backlog.md"
CONFIG_FILE = "Backlog-Config.md"
DAILY_DIR = "Daily Notes"
SECTION = "# Backlog"
DAILY_SECTION = "# Daily Goals"
DEFAULT_CATEGORIES = ("Work", "Home", "Other")
DEFAULT_CATEGORY = "Other"

_TASK = re.compile(r"^([*-]) \[([ xX])\] (.+)$")
_META = re.compile(r"\s*<!--\s*([^>]+?)\s*-->$")
_HEADING = re.compile(r"^#\s")


class BacklogError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class BacklogConfig:
    categories: list[str]
    default: str


@dataclass(frozen=True)
class Item:
    index: int
    text: str
    notes: str | None
    done: bool
    jira: str | None
    category: str

    def as_dict(self) -> dict:
        return asdict(self)


def default_config() -> BacklogConfig:
    return BacklogConfig(list(DEFAULT_CATEGORIES), DEFAULT_CATEGORY)


# -- categories -------------------------------------------------------------

def parse_config(text: str | None) -> BacklogConfig:
    if not text or not text.strip():
        return default_config()
    data: dict = {}
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end > 0:
            try:
                loaded = yaml.safe_load(text[3:end])
                data = loaded if isinstance(loaded, dict) else {}
            except yaml.YAMLError:
                data = {}
    raw = data.get("categories")
    categories = [c.strip() for c in raw if isinstance(c, str) and c.strip()] if isinstance(raw, list) else []
    if not categories:
        return default_config()
    unique = list(dict.fromkeys(categories))
    wanted = data.get("defaultCategory")
    default = wanted.strip() if isinstance(wanted, str) and wanted.strip() else DEFAULT_CATEGORY
    return BacklogConfig(unique, default if default in unique else unique[-1])


def config_text(cfg: BacklogConfig, today: date | None = None) -> str:
    meta = {
        "tags": ["backlog", "config", "ai-brain"],
        "type": "backlog-config",
        "defaultCategory": cfg.default,
        "categories": list(cfg.categories),
        "modified": (today or date.today()).isoformat(),
    }
    return ("---\n" + yaml.safe_dump(meta, sort_keys=False, allow_unicode=True) + "---\n\n# Backlog categories\n\n"
            "Edit the `categories` list in frontmatter, or add/remove categories on NOVA's **Backlog** page.\n")


def _category_name(name: str) -> str:
    trimmed = name.strip()
    if not trimmed:
        raise BacklogError("Category name required")
    if len(trimmed) > 40:
        raise BacklogError("Category name too long (max 40)")
    if "<!--" in trimmed or "-->" in trimmed or "\n" in trimmed or "\r" in trimmed:
        raise BacklogError("Invalid characters in category name")
    return trimmed


def add_category(cfg: BacklogConfig, name: str) -> BacklogConfig:
    trimmed = _category_name(name)
    duplicate = next((c for c in cfg.categories if c.lower() == trimmed.lower()), None)
    if duplicate:
        raise BacklogError(f"Category already exists: {duplicate}")
    return BacklogConfig([*cfg.categories, trimmed], cfg.default)


def remove_category(cfg: BacklogConfig, name: str) -> BacklogConfig:
    trimmed = _category_name(name)
    if trimmed not in cfg.categories:
        raise BacklogError("Category not found", 404)
    if len(cfg.categories) <= 1:
        raise BacklogError("Cannot remove the last category")
    categories = [c for c in cfg.categories if c != trimmed]
    return BacklogConfig(categories, categories[0] if cfg.default == trimmed else cfg.default)


def _category(value: str | None, cfg: BacklogConfig) -> str:
    trimmed = (value or "").strip()
    return trimmed or cfg.default


# -- the list ---------------------------------------------------------------

def empty_backlog(today: date | None = None) -> str:
    iso = (today or date.today()).isoformat()
    return (f"---\ntags: [backlog, ai-brain]\ntype: backlog\ncreated: {iso}\nmodified: {iso}\n---\n\n"
            f"{SECTION}\n\nSomeday/maybe tasks. Add one to today, or start a run when ready.\n\n")


def _range(lines: list[str], heading: str) -> tuple[int, int] | None:
    start = next((i + 1 for i, line in enumerate(lines) if line.strip() == heading), None)
    if start is None:
        return None
    end = next((i for i in range(start, len(lines)) if _HEADING.match(lines[i])), len(lines))
    return start, end


def _is_note(line: str) -> bool:
    return line[:1] in (" ", "\t")


def _dedent(line: str) -> str:
    if line.startswith("  "):
        return line[2:]
    if line.startswith("\t"):
        return line[1:]
    return line.lstrip()


def _block_end(lines: list[str], index: int) -> int:
    end = index + 1
    while end < len(lines) and _is_note(lines[end]):
        end += 1
    return end


def _notes(lines: list[str], index: int) -> str | None:
    joined = "\n".join(_dedent(line) for line in lines[index + 1:_block_end(lines, index)]).rstrip()
    return joined or None


def _body(body: str, cfg: BacklogConfig) -> tuple[str, str | None, str]:
    text, jira, raw_category = body.strip(), None, None
    match = _META.search(text)
    while match:
        inner = match.group(1).strip()
        if inner.startswith("jira:"):
            jira = inner[5:].strip()
        elif inner.startswith("cat:"):
            raw_category = inner[4:].strip()
        text = text[:match.start()].rstrip()
        match = _META.search(text)
    return text, jira, _category(raw_category, cfg)


def _lines(text: str) -> list[str]:
    return re.split(r"\r?\n", text)


def _task_indices(lines: list[str]) -> list[int]:
    found = _range(lines, SECTION)
    if not found:
        return []
    return [i for i in range(*found) if _TASK.match(lines[i])]


def _task_line(done: bool, text: str, jira: str | None, category: str, cfg: BacklogConfig) -> str:
    line = f"- [{'x' if done else ' '}] {text}"
    if jira:
        line += f" <!-- jira:{jira} -->"
    if category != cfg.default:
        line += f" <!-- cat:{category} -->"
    return line


def _task_block(done: bool, text: str, notes: str | None, jira: str | None, category: str,
                cfg: BacklogConfig) -> list[str]:
    note_lines = [f"  {line}" for line in notes.strip().split("\n")] if notes and notes.strip() else []
    return [_task_line(done, text, jira, category, cfg), *note_lines]


def parse(text: str, cfg: BacklogConfig) -> list[Item]:
    lines = _lines(text)
    items = []
    for i in _task_indices(lines):
        match = _TASK.match(lines[i])
        item_text, jira, category = _body(match.group(3), cfg)
        items.append(Item(i, item_text, _notes(lines, i), match.group(2) != " ", jira, category))
    return items


def add(text: str, item_text: str, category: str | None, cfg: BacklogConfig, notes: str | None = None) -> str:
    item_text = item_text.strip()
    if not item_text:
        raise BacklogError("Task text required")
    lines = _lines(text if text and text.strip() else empty_backlog())
    block = _task_block(False, item_text, notes, None, _category(category, cfg), cfg)
    found = _range(lines, SECTION)
    if not found:
        lines += ["", SECTION, "", *block]
        return "\n".join(lines)
    start, end = found
    insert_at = end
    for i in range(end - 1, start - 1, -1):
        if _TASK.match(lines[i]):
            insert_at = _block_end(lines, i)
            break
        if i == start:
            insert_at = start
    lines[insert_at:insert_at] = block
    return "\n".join(lines)


def _task_at(lines: list[str], index: int) -> re.Match:
    if index < 0 or index >= len(lines):
        raise BacklogError("Invalid index")
    if index not in _task_indices(lines):
        raise BacklogError("Line is not a backlog task")
    return _TASK.match(lines[index])


_UNSET = object()


def update(content: str, index: int, cfg: BacklogConfig, *, done=_UNSET, text=_UNSET, notes=_UNSET,
           category=_UNSET) -> str:
    """Patch one task: any of done, text, notes, category; what is not patched stays."""
    lines = _lines(content)
    match = _task_at(lines, index)
    old_text, jira, old_category = _body(match.group(3), cfg)
    new_done = done if done is not _UNSET else ("[x]" in lines[index] or "[X]" in lines[index])
    new_text = str(text).strip() if text is not _UNSET else old_text
    new_category = _category(category, cfg) if category is not _UNSET else old_category
    new_notes = ((notes or "").strip() or None) if notes is not _UNSET else _notes(lines, index)
    if not new_text:
        raise BacklogError("Task text required")
    lines[index:_block_end(lines, index)] = _task_block(bool(new_done), new_text, new_notes, jira, new_category, cfg)
    return "\n".join(lines)


def delete(text: str, index: int, cfg: BacklogConfig) -> str:
    lines = _lines(text)
    _task_at(lines, index)
    del lines[index:_block_end(lines, index)]
    return "\n".join(lines)


def move(text: str, index: int, direction: str, cfg: BacklogConfig, position: int | None = None) -> str:
    """up, down, top, or "to" `position` (0 = first place, as the list shows it after the move)."""
    if direction not in ("up", "down", "top", "to"):
        raise BacklogError("direction must be up, down, top, or to")
    lines = _lines(text)
    tasks = _task_indices(lines)
    if index not in tasks:
        raise BacklogError("Item not found", 404)
    pos = tasks.index(index)
    if direction == "to":
        if not isinstance(position, int) or isinstance(position, bool) or not 0 <= position < len(tasks):
            raise BacklogError(f"position must be 0 to {len(tasks) - 1}")
        if position == pos:
            return text
    if direction in ("up", "top") and pos == 0:
        raise BacklogError("Already at top")
    if direction == "down" and pos == len(tasks) - 1:
        raise BacklogError("Already at bottom")
    end = _block_end(lines, index)
    block = lines[index:end]
    del lines[index:end]
    rest = _task_indices(lines)
    if direction == "to":
        at = rest[position] if position < len(rest) else _block_end(lines, rest[-1])
    elif direction == "top":
        at = rest[0]
    elif direction == "up":
        at = rest[pos - 1]
    else:  # the task that followed is now at `pos`: go after its block
        at = _block_end(lines, rest[pos])
    lines[at:at] = block
    return "\n".join(lines)


# -- today's daily note -----------------------------------------------------

def daily_note_name(now: datetime) -> str:
    day = now.day
    suffix = "th" if 11 <= day % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{DAILY_DIR}/{now.strftime('%B')} {day}{suffix}, {now.year}.md"


def empty_daily_note(now: datetime) -> str:
    return (f"---\ndoctype: daily\ntags:\n  - status\n  - dailynote\ndate: {now.strftime('%Y-%m-%dT%H:%M')}\n---\n\n"
            f"# Thoughts\n\n\n\n{DAILY_SECTION}\n\n# Summary\n\n")


def add_to_today(daily: str | None, item: Item, now: datetime) -> tuple[str, bool]:
    """Today's note with the item under `# Daily Goals`, and whether it was already there."""
    task_text = f"{item.text} ({item.jira})" if item.jira else item.text
    block = [f"- [ ] {task_text}", *([f"  {line}" for line in item.notes.split("\n")] if item.notes else [])]
    content = daily or ""
    if not content.strip():
        return empty_daily_note(now).replace("# Summary", "\n".join(block) + "\n\n# Summary", 1), False
    lines = _lines(content)
    found = _range(lines, DAILY_SECTION)
    if found and task_text in {m.group(3).strip() for line in lines[found[0]:found[1]]
                               if (m := _TASK.match(line))}:
        return content, True
    if not found:
        lines += ["", DAILY_SECTION, "", *block]
        return "\n".join(lines), False
    start, end = found
    insert_at = start
    for i in range(start, end):
        if _TASK.match(lines[i]):
            insert_at = _block_end(lines, i)
    if insert_at == start:
        while insert_at < end and not lines[insert_at].strip():
            insert_at += 1
    lines[insert_at:insert_at] = block
    return "\n".join(lines), False


# -- files ------------------------------------------------------------------

def version(path: Path) -> str:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return "missing"
    return f"{stat.st_mtime_ns}:{stat.st_size}"


def read(path: Path) -> tuple[str | None, str]:
    try:
        return path.read_text(encoding="utf-8"), version(path)
    except FileNotFoundError:
        return None, "missing"


def write(path: Path, text: str, expected: str | None) -> str:
    """Write unless the file changed since `expected` was read (None: no check). Returns the new version."""
    if expected is not None and version(path) != expected:
        raise BacklogError(f"{path.name} changed in Obsidian since NOVA read it. Reload and try again.", 409)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.nova-tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return version(path)


def now() -> datetime:
    return datetime.now()
