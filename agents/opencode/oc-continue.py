#!/usr/bin/env python3
"""oc-continue — pick up a Claude Code session in opencode (e.g. after Claude's usage limit).

    oc-continue                      # latest Claude Code session for this folder → opencode
    oc-continue --session <id>       # a specific session
    oc-continue --print              # just show the handover
    oc-continue -- -m opencode/glm-5.3-flash-free   # extra args after -- go to opencode

Reads the session's transcript (~/.claude/projects/<folder>/<session>.jsonl) and builds a short
handover: what you asked for, your latest messages, Claude's last replies, files it changed, its
last todo list, the last commands it ran, and `git status`. Things that look like secrets are
masked. opencode then starts with that handover as its first prompt, in the same folder, with
the same skills, rules, MCP tools and hooks as Claude Code.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

# Mask only what really looks like a secret. Paths, ids, dates and IPs stay readable: the next agent
# needs them to keep working (jevlib.redact is tuned for sending text to Jev and is too aggressive here).
_SECRETS = [
    (re.compile(r"(?i)\b(api[_-]?key|token|secret|password|passwd|bearer|authorization)\b(\s*[:=]\s*|\s+)"
                r"(?!\[)[\"']?[^\s\"',;]{8,}"), r"\1\2[redacted]"),
    (re.compile(r"\b(sk-ant-|sk-|ghp_|gho_|github_pat_|xox[bpa]-|AKIA)[A-Za-z0-9_-]{10,}"), "[redacted-key]"),
    (re.compile(r"\b[a-fA-F0-9]{32,}\b"), "[redacted-hex]"),
]


def scrub(text: str) -> str:
    for pattern, repl in _SECRETS:
        text = pattern.sub(repl, text)
    return text


PROJECTS = Path(os.environ.get("CLAUDE_PROJECTS_DIR", Path.home() / ".claude/projects"))
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
BUDGET = 12_000  # characters of handover


def project_dir(cwd: str) -> Path:
    return PROJECTS / re.sub(r"[^A-Za-z0-9]", "-", cwd)


def find_session(cwd: str, session: str | None) -> Path | None:
    if session:
        return next(PROJECTS.glob(f"*/{session}.jsonl"), None)
    d = project_dir(cwd)
    files = sorted(d.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True) if d.is_dir() else []
    return files[0] if files else None


def user_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # typed text plus pasted images: keep the text blocks
        return "\n".join(b.get("text", "") for b in content
                         if isinstance(b, dict) and b.get("type") == "text")
    return ""


def read_session(path: Path) -> dict:
    asked: list[str] = []
    replies: list[str] = []
    files: list[str] = []
    commands: list[str] = []
    todos: list[dict] = []
    last_ts = ""
    for line in path.open(errors="replace"):
        try:
            o = json.loads(line)
        except ValueError:
            continue
        last_ts = o.get("timestamp") or last_ts
        msg = o.get("message") or {}
        content = msg.get("content")
        if o.get("type") == "user":
            text = user_text(content).strip()
            if text and not text.startswith("<") and not o.get("isMeta"):
                asked.append(text)
        elif o.get("type") == "assistant" and isinstance(content, list):
            texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
            if any(t.strip() for t in texts):
                replies.append("\n".join(texts).strip())
            for b in content:
                if not (isinstance(b, dict) and b.get("type") == "tool_use"):
                    continue
                inp = b.get("input") or {}
                if b.get("name") in EDIT_TOOLS:
                    f = inp.get("file_path") or inp.get("notebook_path")
                    if f:
                        files = [x for x in files if x != f] + [f]
                elif b.get("name") == "Bash" and inp.get("command"):
                    commands.append(str(inp["command"]).splitlines()[0][:200])
                elif b.get("name") == "TodoWrite" and isinstance(inp.get("todos"), list):
                    todos = inp["todos"]
    return {"asked": asked, "replies": replies, "files": files[-20:], "commands": commands[-8:],
            "todos": todos, "last": last_ts}


def git_status(cwd: str) -> str:
    try:
        out = subprocess.run(["git", "status", "--short", "--branch"], cwd=cwd, capture_output=True,
                             text=True, timeout=10)
        return "\n".join(out.stdout.splitlines()[:40]) if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def clip(text: str, n: int) -> str:
    text = text.strip()
    return text if len(text) <= n else text[:n] + " …"


def build_handover(path: Path, cwd: str) -> str:
    s = read_session(path)
    parts = [
        f"You are continuing work that was started in Claude Code (session {path.stem}, last activity "
        f"{s['last'] or 'unknown'}), most likely stopped by Claude's usage limit. Below is a handover from "
        "its transcript. Pick up where it left off: first check the current state (files, git status, "
        "tests) — the last step may be half done — then continue. Follow the same rules and skills.",
        f"Working folder: {cwd}",
    ]
    if s["asked"]:
        parts.append("## What the user asked for (first message)\n" + clip(s["asked"][0], 1500))
        later = s["asked"][1:][-5:]
        if later:
            parts.append("## The user's latest messages (oldest first)\n" +
                         "\n".join(f"- {clip(t, 500)}" for t in later))
    if s["replies"]:
        parts.append("## Claude's last replies (oldest first)\n" +
                     "\n\n".join(clip(t, 900) for t in s["replies"][-3:]))
    if s["todos"]:
        parts.append("## Claude's last todo list\n" + "\n".join(
            f"- [{t.get('status', '?')}] {t.get('content') or t.get('activeForm', '')}" for t in s["todos"]))
    if s["files"]:
        parts.append("## Files Claude changed (most recent last)\n" + "\n".join(f"- {f}" for f in s["files"]))
    if s["commands"]:
        parts.append("## Last commands Claude ran\n" + "\n".join(f"- `{c}`" for c in s["commands"]))
    gs = git_status(cwd)
    if gs:
        parts.append("## git status now\n```\n" + gs + "\n```")
    text = scrub("\n\n".join(parts))
    return text if len(text) <= BUDGET else text[:BUDGET] + "\n…(handover cut to fit)"


def main() -> int:
    p = argparse.ArgumentParser(prog="oc-continue", description=__doc__.splitlines()[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("--session", help="Claude Code session id (default: latest for this folder)")
    p.add_argument("--print", action="store_true", help="print the handover instead of starting opencode")
    p.add_argument("opencode_args", nargs="*", help="extra arguments for opencode (after --)")
    a = p.parse_args()
    cwd = os.getcwd()
    path = find_session(cwd, a.session)
    if path is None:
        where = f"session {a.session}" if a.session else f"any Claude Code session for {cwd}"
        print(f"oc-continue: couldn't find {where} (looked in {PROJECTS}).", file=sys.stderr)
        return 1
    handover = build_handover(path, cwd)
    if a.print:
        print(handover)
        return 0
    opencode = os.environ.get("OPENCODE_BIN") or str(Path.home() / ".local/bin/opencode")
    print(f"oc-continue: handing session {path.stem} ({len(handover):,} chars) to opencode…", file=sys.stderr)
    os.execv(opencode, [opencode, "--prompt", handover, *a.opencode_args])
    return 0


if __name__ == "__main__":
    sys.exit(main())
