#!/usr/bin/env python3
"""The brain preamble the session-start hook adds: the read cascade, the hot cache, today's daily note and the
user model from NOVA's memory. Prints nothing when no brain folder is set ([hooks] brain_dir in nova.toml)."""
from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import nova_settings  # noqa: E402

MAX_HOT, MAX_DAILY = 3000, 4000


def _head(path: Path, limit: int) -> str:
    try:
        return path.read_bytes()[:limit].decode("utf-8", "replace")
    except OSError:
        return ""


def user_model() -> str:
    request = urllib.request.Request(f"{nova_settings.nova_url()}/api/memory/user-model",
                                     headers={"X-Nova-Token": nova_settings.token()})
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return str(json.load(response).get("user_model") or "")
    except Exception:  # noqa: BLE001 - NOVA down or no model yet: the preamble goes without it
        return ""


def preamble() -> str:
    brain = nova_settings.brain_dir()
    if brain is None:
        return ""
    root = f"{brain}/"
    parts = [f"""## AI Brain — mandatory read (before substantive work)

**Complete this read cascade before planning, implementing, or answering non-trivial questions.** The hot cache below is a summary only — not a substitute for repo profiles.

1. Read `hot.md` (excerpt below if found).
2. If the task names a repo, read `{root}Repos/<repo>.md` via the `Read` tool before writing a plan.
3. Run `memory_search` (NOVA's memory tools) for the topic — capture prior decisions and gotchas.
4. Read `{root}_index.md` or `Errors/` / `Tools/` notes when debugging or choosing approaches.

Skip only for typo fixes, one-line edits, or trivial git status checks.

**KB_DIR:** `{root}`
"""]
    hot = _head(brain / "hot.md", MAX_HOT)
    if hot:
        parts.append(f"### Hot cache excerpt\n\n{hot}\n")
    note = nova_settings.daily_note()
    daily = _head(note, MAX_DAILY) if note else ""
    if daily:
        parts.append(f"### Today's daily note ({note.name})\n\n{daily}\n")
    model = user_model()
    if model:
        parts.append(f"### User model (NOVA memory)\n\n{model}\n")
    parts.append("---\n*Brain context loaded. You MUST still read repo profiles when the task is repo-specific or non-trivial.*")
    return "\n".join(parts)


if __name__ == "__main__":
    text = preamble()
    if text:
        print(text)
