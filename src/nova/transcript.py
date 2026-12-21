"""The messages in a Claude agent's context right now, read from the Claude CLI's own session file."""

from __future__ import annotations

import json
from collections import deque
from datetime import datetime
from pathlib import Path

from nova.backends import _claude_session, valid_session

ITEM_CHARS = 4000
FULL_CHARS = 400_000
MAX_ITEMS = 2000
# rows Claude Code writes for a slash command it ran itself (/compact): not messages anyone wrote or read
COMMAND_ROWS = ("<command-name>", "<local-command-stdout>", "<local-command-caveat>")


def find_session(projects: Path, session_id: str | None) -> Path | None:
    """`<projects>/*/<session_id>.jsonl` (the newest if several), never a file that resolves outside `projects`."""
    if not valid_session(session_id) or not _claude_session(session_id) or not projects.is_dir():
        return None
    root = projects.resolve()
    found = []
    for folder in projects.iterdir():
        path = folder / f"{session_id}.jsonl"
        if path.is_file() and path.resolve().is_relative_to(root):
            found.append(path)
    return max(found, key=lambda p: p.stat().st_mtime, default=None)


def _flat(content) -> str:
    """A tool result's content as text: list blocks joined, an image as `[image]`."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(str(block.get("text") or ""))
        elif isinstance(block, dict) and block.get("type") == "image":
            parts.append("[image]")
    return "\n".join(parts)


def _blocks(content, summary: bool, names: dict[str, str]):
    """(kind, tool, text) per content block of one message."""
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    if not isinstance(content, list):
        return
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            yield "summary" if summary else "text", None, str(block.get("text") or "")
        elif kind == "thinking":
            if block.get("thinking"):
                yield "thinking", None, str(block["thinking"])
        elif kind == "tool_use":
            if block.get("id"):
                names[str(block["id"])] = str(block.get("name") or "")
            yield "tool_use", block.get("name"), json.dumps(block.get("input"), separators=(",", ":"), ensure_ascii=False)
        elif kind == "tool_result":
            yield "tool_result", names.get(str(block.get("tool_use_id"))), _flat(block.get("content"))
        elif kind == "image":
            yield "image", None, "[image]"


def _walk(path: Path, full: int | None):
    """One pass over the file: the newest MAX_ITEMS items (texts cut to ITEM_CHARS), how many there were in all,
    their characters, the compactions, and item `full` in full."""
    items: deque[dict] = deque(maxlen=MAX_ITEMS)
    names: dict[str, str] = {}
    count = chars = compactions = 0
    whole: tuple[str, int] | None = None
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("isSidechain"):
                continue
            if row.get("type") == "system" and row.get("subtype") == "compact_boundary":
                items.clear()
                names, whole, count, chars = {}, None, 0, 0
                compactions += 1
                continue
            if row.get("type") not in ("user", "assistant") or not isinstance(row.get("message"), dict):
                continue
            message = row["message"]
            role = "assistant" if (message.get("role") or row["type"]) == "assistant" else "user"
            if role == "user" and _flat(message.get("content")).lstrip().startswith(COMMAND_ROWS):
                continue
            for kind, tool, text in _blocks(message.get("content"), bool(row.get("isCompactSummary")), names):
                if count == full:
                    whole = (text[:FULL_CHARS], len(text))
                items.append({"n": count, "role": role, "kind": kind, "tool": tool or None,
                              "text": text[:ITEM_CHARS], "chars": len(text), "cut": len(text) > ITEM_CHARS})
                count += 1
                chars += len(text)
    return list(items), count, chars, compactions, whole


def read_items(path: Path) -> tuple[list[dict], int, int, int]:
    """The newest items in the context, oldest first, their characters in all, how many older ones were left out,
    and how many compactions the session had."""
    items, count, chars, compactions, _ = _walk(path, None)
    return items, chars, count - len(items), compactions


def read_item(path: Path, n: int) -> tuple[dict | None, int]:
    """Item `n` with its text cut only at FULL_CHARS (None when there is no such item), and the compactions."""
    _, count, _, compactions, whole = _walk(path, n)
    if not 0 <= n < count or whole is None:
        return None, compactions
    text, chars = whole
    return {"n": n, "text": text, "chars": chars, "cut": chars > FULL_CHARS}, compactions


def _time(text) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


def last_answer(path: Path, before: str) -> str | None:
    """The uuid of the agent's last answer (not a sub-agent's) written no later than `before` (an ISO time):
    the point `--resume-session-at` can cut the session at. None when there is none."""
    limit = _time(before)
    found = None
    if limit is None:
        return None
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("isSidechain") or row.get("type") != "assistant":
                continue
            when = _time(row.get("timestamp"))
            if when is not None and when <= limit and valid_session(row.get("uuid")):
                found = row["uuid"]
    return found
