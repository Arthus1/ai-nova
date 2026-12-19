#!/usr/bin/env python3
"""NOVA's hooks for Claude Code (registered in ~/.claude/settings.json by `nova agents install claude-code`).

  nova_hooks.py <hook>       hook ∈ session-start | prompt-submit | pre-bash | pre-edit |
                                    pre-tool | post-tool | session-end

Reads Claude Code's hook payload (JSON on stdin) and answers in Claude's hook output format.
A hook must never break a session: any internal error → exit 0 with no output.

NOVA's runs (NOVA_RUN_ID set by the runner) skip the session reminders: the runner already
injects the brain context, and the session-end feedback is for your own sessions. Settings come
from NOVA's config (nova_settings.py).
"""

from __future__ import annotations

import datetime as _dt
import fnmatch
import functools
import json
import os
import re
import shlex
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import nova_settings  # noqa: E402

HOME = Path.home()
CLAUDE_HOME = Path(os.environ.get("CLAUDE_HOME", HOME / ".claude"))
STATE_DIR = nova_settings.data_dir() / "hooks"
SKILL_DIRS = [CLAUDE_HOME / "skills", CLAUDE_HOME / "skills-archive", CLAUDE_HOME / "skills-quarantine"]
READONLY_CMDS = {
    "ls", "cat", "head", "tail", "less", "more", "wc", "file", "stat", "find", "tree", "grep",
    "rg", "diff", "sha256sum", "md5sum", "realpath", "readlink", "du", "test", "[", "[[", "echo", "printf",
    "cut", "tr", "basename", "dirname", "jq", "jevq", "column", "nl", "comm", "paste", "fold", "od", "xxd",
    "strings", "pwd", "which", "type", "true", "false", "date", "whoami", "printenv", "cmp",
    "ps", "pgrep", "pstree", "ss", "modinfo", "lsmod",
    # shell built-ins that only steer the script
    "read", "continue", "break", "exit", "return", "shift", ":", "set", "export", "local", "unset", "wait",
    # read-only unless a flag says otherwise (see _readonly_use)
    "sed", "awk", "gawk", "sort", "uniq", "git", "curl", "python3", "python",
    "systemctl", "journalctl", "sqlite3",
}
GIT_READ = {"status", "log", "show", "diff", "ls-files", "ls-tree", "rev-parse", "blame", "describe",
            "shortlog", "grep", "cat-file", "branch"}
# systemctl reads units; anything not listed (start/stop/restart/daemon-reexec/…) can change state.
SYSTEMCTL_READ = {"status", "list-units", "list-unit-files", "list-sockets", "list-timers", "list-jobs",
                  "list-dependencies", "show", "cat", "is-active", "is-enabled", "is-failed",
                  "get-default", "show-environment", "help"}
# journalctl keeps logs; these flags delete, rotate or re-key them.
JOURNALCTL_WRITE = ("--vacuum", "--rotate", "--flush", "--sync", "--setup-keys", "--update-catalog",
                    "--relinquish-var", "--smart-relinquish-var")
SCRIPT_RUNNERS = {"bash", "sh", "zsh", "python3", "python", "node"}
# Shell syntax around simple commands: loop/case headers only list words; prefixes precede a command.
SHELL_HEADERS = {"for", "select", "case"}
SHELL_PREFIX = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "time"}
SHELL_END = {"done", "fi", "esac", "}", "in", ";;"}
PY_WRITES = re.compile(r"\b(open|write|os|shutil|subprocess|pathlib|Path|rename|replace|remove|unlink|rmtree|"
                       r"mkdir|makedirs|system|exec|eval|compile|__import__|copy\w*|touch|chmod|io)\b")
REDIRECTS = (">", ">>", ">|", "&>", "&>>", ">&")
# `cd` writes nothing itself, but a later relative path may land in a skills folder: see _cd


def load_env() -> None:
    """Make the env file NOVA's config names ([jev] env_file) visible to this hook and what it starts."""
    path = nova_settings.env_file()
    if path is None:
        return
    try:
        for line in path.read_text().splitlines():
            m = re.match(r"^\s*([A-Z_][A-Z0-9_]*)=(.*)$", line)
            if m and m.group(1) not in os.environ:
                os.environ[m.group(1)] = m.group(2).strip().strip("'\"")
    except OSError:
        pass


def out(obj: dict | None) -> None:
    if obj:
        print(json.dumps(obj))


def context(event: str, text: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def deny(reason: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                   "permissionDecision": "deny", "permissionDecisionReason": reason}}


def headless() -> bool:
    return nova_settings.headless()


def once_per(key: str) -> bool:
    """True the first time `key` is seen (marker file), False afterwards."""
    marker = STATE_DIR / re.sub(r"[^A-Za-z0-9_.-]", "_", key)
    if marker.exists():
        return False
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        marker.touch()
    except OSError:
        pass
    return True


# ── skill folder gates ─────────────────────────────────────────────────────────

SKILL_GATE_MSG = (
    "Blocked: writes to the Claude skills folders (~/.claude/skills, skills-archive, "
    "skills-quarantine) must go through NOVA so the security scanner runs: "
    "POST {url}/api/skills/manage (create/patch/edit/write_file) or "
    "/api/skills/transition. Allowed: read-only commands (ls, cat, grep, sed -n, awk without "
    "'>', git log/diff, curl without -o, python3 -c that only parses), and running a skill's own "
    "~/.claude/skills/<name>/scripts/* with bash/python3. Use absolute paths instead of `cd` "
    "into a skills folder: after such a cd, any command that could write is blocked."
)


def skills_url() -> str:
    """Where the skills API lives: NOVA."""
    return nova_settings.nova_url()


def skill_gate_msg() -> str:
    return SKILL_GATE_MSG.format(url=skills_url())


@functools.cache  # one hook call checks many words; the folders are listed once per process
def _linked(dirs: tuple[Path, ...]) -> tuple[Path, ...]:
    found: list[Path] = []
    for d in dirs:
        try:
            found += [e.resolve() for e in d.iterdir() if e.is_symlink()]
        except OSError:
            pass
    return tuple(found)


def _gated_dirs() -> list[Path]:
    """The skills folders, and the real folder of every linked skill in them: a write there changes a skill too."""
    return [*SKILL_DIRS, *_linked(tuple(SKILL_DIRS))]


def _mentions_skill_dir(text: str) -> bool:
    for d in _gated_dirs():
        for form in (str(d), "~/" + str(d.relative_to(HOME)) if d.is_relative_to(HOME) else str(d),
                     "$HOME/" + str(d.relative_to(HOME)) if d.is_relative_to(HOME) else str(d)):
            if re.search(re.escape(form) + r"(/|\b|$)", text):
                return True
    return False


CONTROL_OPS = {";", "&&", "||", "|", "&", "|&", "\n", "(", ")"}


def _segments(command: str) -> list[list[str]]:
    """Split a shell command into simple commands (quote-aware), as token lists."""
    lex = shlex.shlex(command, posix=True, punctuation_chars=";&|()<>")
    lex.whitespace_split = True
    lex.commenters = ""
    segs: list[list[str]] = [[]]
    try:
        for tok in lex:
            if tok in CONTROL_OPS:
                segs.append([])
            else:
                segs[-1].append(tok)
    except ValueError:  # unbalanced quotes: fall back to a plain split
        return [command.split()]
    return [s for s in segs if s]


def _substitutions(command: str) -> tuple[str, list[str]]:
    """Pull $(…), <(…), >(…) and `…` out of a command (they run too): (outer, [inner commands])."""
    out: list[str] = []
    inner: list[str] = []
    i, n, single = 0, len(command), False
    while i < n:
        c = command[i]
        if c == "'" and (i == 0 or command[i - 1] != "\\"):
            single = not single
        elif not single and command.startswith(("$(", "<(", ">("), i):
            depth, j = 1, i + 2
            while j < n and depth:
                depth += {"(": 1, ")": -1}.get(command[j], 0)
                j += 1
            inner.append(command[i + 2:j - 1])
            out.append("__SUBST__")  # no spaces: `T=$(…)` stays one assignment word
            i = j
            continue
        elif not single and c == "`":
            j = command.find("`", i + 1)
            if j == -1:
                break
            inner.append(command[i + 1:j])
            out.append("__SUBST__")
            i = j + 1
            continue
        out.append(c)
        i += 1
    return "".join(out), inner


def _resolve(word: str) -> Path | None:
    """A literal path (~ and $HOME expanded), or None when it depends on something we can't see."""
    w = word.replace("$HOME", str(HOME)).replace("${HOME}", str(HOME))
    if "$" in w or "__SUBST__" in w or "*" in w or "?" in w:
        return None
    return Path(os.path.expanduser(w))


def _where(path: Path | None) -> str:
    """Where relative paths from `path` lead: "within" a skills folder (any relative path may write
    there), "above" one (only a path naming `skills`, a glob or a variable can reach it), or ""."""
    if path is None:
        return "within"  # unknown folder: assume the worst
    p = Path(os.path.normpath(path))
    gated = _gated_dirs()
    if any(p == d or d in p.parents for d in gated):
        return "within"
    if any(p in d.parents for d in gated):
        return "above"
    return ""


# From a parent folder, a relative word reaches skills only if it names it, globs or expands with a
# variable. A $(…) placeholder is not checked here: _substitutions() already replays the inner
# command, and seeing the placeholder as a path blocked plain read-only probes like
# `systemctl status $(…)` (2026-11-19).
_REACHES_FROM_ABOVE = re.compile(r"skills|[*?$]")


def _risky_relative(word: str, place: str) -> bool:
    if not place or word.startswith(("/", "~")) or word in ("/dev/null", "&"):
        return False
    if place != "within" and re.match(r"https?://", word) and "skills" not in word:
        # A web address is not a path: its "?" and "*" are not globs (a YouTube link blocked mpv, 2026-11-25).
        return False
    if place != "within" and re.search(r"\s", word) and "skills" not in word:
        # A quoted argument containing whitespace (SQL, a message) is not a path or glob
        # from a parent folder; only a token naming skills can reach them.
        return False
    return place == "within" or bool(_REACHES_FROM_ABOVE.search(word))


def _cd(words: list[str], cwd: Path | None) -> Path | None:
    target = words[1] if len(words) > 1 and not words[1].startswith("-") else "~"
    if target == "-":
        return None
    p = _resolve(target)
    if p is None:
        return None
    if p.is_absolute():
        return p
    return (cwd / p) if cwd is not None else None


def _is_skill_script(words: list[str]) -> bool:
    """`bash|python3 … ~/.claude/skills/<name>/scripts/<file>`: a skill's own, scanned script."""
    args = [w for w in words[1:] if not w.startswith("-")]
    if not args or words[1:2] == ["-c"]:
        return False
    p = _resolve(args[0])
    if p is None:
        return False
    p = Path(os.path.normpath(p))
    active = CLAUDE_HOME / "skills"
    try:
        rel = p.relative_to(active)
    except ValueError:
        return False
    return len(rel.parts) >= 3 and rel.parts[1] == "scripts" and ".." not in rel.parts


def _readonly_use(cmd: str, words: list[str]) -> bool:
    """Whether this command, with these arguments, can only read."""
    args = words[1:]
    if cmd == "find":
        return not any(w in ("-delete", "-exec", "-execdir", "-fprint", "-fprintf", "-fls", "-ok", "-okdir")
                       for w in args)
    if cmd == "sed":
        if any(a.startswith("-i") or a.startswith("--in-place") or a in ("-f", "--file") for a in args):
            return False
        return not any(re.search(r"(^|[;}\n/])\s*[gpIiMme0-9]*[wW]\s", a) for a in args if not a.startswith("-"))
    if cmd in ("awk", "gawk"):
        if any(a in ("-f", "-i", "--file", "--include") or a.startswith("-i") for a in args):
            return False
        program = next((a for a in args if not a.startswith("-")), "")
        # writes: `print > "f"`, `printf … >> f`, `print | "cmd"`, `"cmd" | getline`, system(…).
        # A `|` or `>` inside a /regex/ or a comparison is fine.
        return not re.search(r"\bprintf?\b[^;}]*(>|\|)|\|\s*getline|\bsystem\s*\(", program)
    if cmd == "sort":
        return not any(a.startswith("-o") or a.startswith("--output") for a in args)
    if cmd == "curl":  # "curl without -o": -o/-O/--output/--remote-name write a file
        return not any(re.match(r"-[A-Za-z]*[oO]|--output\b|--remote-name", a) for a in args)
    if cmd == "uniq":
        return len([a for a in args if not a.startswith("-")]) <= 1
    if cmd == "git":
        rest = list(args)
        while rest and rest[0].startswith("-"):  # -C path, -c k=v, --no-pager …
            flag = rest.pop(0)
            if flag in ("-C", "-c", "--git-dir", "--work-tree") and rest:
                rest.pop(0)
        sub = rest[0] if rest else ""
        if sub == "branch":
            return all(a in ("-a", "-r", "-v", "-vv", "-l", "--list", "--all", "--show-current") for a in rest[1:])
        return sub in GIT_READ
    if cmd == "curl":
        # `-o` writes only its target, so an absolute target outside the skills folders is fine
        # (http probes to /tmp, /dev/null). Anything relative or naming skills stays blocked.
        rest = list(args)
        while any(a in ("-o", "--output") for a in rest):
            i = next(i for i, a in enumerate(rest) if a in ("-o", "--output"))
            if i + 1 >= len(rest):
                return False
            target = rest[i + 1]
            if target == "/dev/null" or (target.startswith(("/", "~")) and not _mentions_skill_dir(target)):
                del rest[i:i + 2]
                continue
            return False
        for a in rest:
            if a in ("--output", "--remote-name", "--remote-name-all", "--dump-header", "--cookie-jar",
                     "--create-dirs", "--output-dir", "--config"):
                return False
            if a.startswith("-") and not a.startswith("--") and any(ch in a[1:] for ch in "oODcK"):
                return False
        return True
    if cmd == "systemctl":
        sub = next((a for a in args if not a.startswith("-")), "")
        return not sub or sub in SYSTEMCTL_READ
    if cmd == "journalctl":
        return not any(a.startswith(JOURNALCTL_WRITE) for a in args)
    if cmd == "sqlite3":
        # Without -readonly (or a mode=ro URI) the CLI can INSERT/UPDATE/create files;
        # -cmd/-init run SQL up front.
        if any(a in ("-cmd", "--cmd", "-init") for a in args):
            return False
        return any(a in ("-readonly", "--readonly") or "mode=ro" in a for a in args)
    if cmd in ("python3", "python"):
        if len(args) >= 2 and args[0] == "-c":
            return not PY_WRITES.search(args[1])
        return False
    return cmd in READONLY_CMDS


def skill_write_gate(command: str, cwd: str = "", _place: str = "") -> dict | None:
    """Deny shell commands that could write into a skills folder. Reads stay allowed."""
    if nova_settings.setting("NOVA_SKILL_GATE", "1").lower() in ("0", "off", "false"):
        return None
    start = Path(cwd) if cwd else None
    # Run only when the command names a skills folder, mentions "skills" (relative paths after a
    # cd into ~/.claude), or starts within/above one.
    if not (_place or _mentions_skill_dir(command) or re.search(r"\bskills\b", command)
            or (start and _where(start))):
        return None
    outer, inner = _substitutions(command)
    here: Path | None = start
    place = _place or (_where(start) if start else "")
    worst = place
    for seg in _segments(outer):
        # Redirect targets: a skills path, or a relative path that can reach one from here.
        for i, tok in enumerate(seg[:-1]):
            if tok in REDIRECTS:
                target = seg[i + 1]
                if tok == ">&" and target.isdigit() or target in ("/dev/null", "&"):
                    continue
                if _mentions_skill_dir(target) or _risky_relative(target.replace("$HOME", "~"), place):
                    return deny(skill_gate_msg())
        words = [t for i, t in enumerate(seg)
                 if t not in REDIRECTS and t != "<"
                 and not (i > 0 and seg[i - 1] in REDIRECTS + ("<",))
                 and not (t.isdigit() and i + 1 < len(seg) and seg[i + 1] in REDIRECTS)]
        mentions = any(_mentions_skill_dir(w) for w in words)
        # `FOO=bar cmd`, `do cmd`, `then cmd`, `do d=$(…)`: drop assignments and keywords in any order
        while words and (words[0] in SHELL_PREFIX or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0])):
            words.pop(0)
        if not words or words[0] in SHELL_END or words[0] in SHELL_HEADERS:
            continue  # nothing runs here (loop/case headers only list words)
        cmd = os.path.basename(words[0])
        if cmd == "parallel":  # runs arbitrary commands on names piped in
            return deny(skill_gate_msg())
        if cmd == "xargs":  # judged by the command it runs (names may come from the skills folder)
            rest = words[1:]
            while rest and rest[0].startswith("-"):
                flag = rest.pop(0)
                if flag in ("-n", "-I", "-P", "-L", "-d", "-s", "-E", "-a") and rest:
                    rest.pop(0)
            inner_cmd = os.path.basename(rest[0]) if rest else "echo"
            if not _readonly_use(inner_cmd, rest or ["echo"]):
                return deny(skill_gate_msg())
            continue
        if cmd == "cd":
            here = _cd(words, here)
            place = _where(here)
            worst = "within" if "within" in (worst, place) else (worst or place)
            continue
        if not (mentions or (place == "within") or any(_risky_relative(w, place) for w in words[1:])):
            continue
        if cmd in SCRIPT_RUNNERS and _is_skill_script(words):
            continue
        if not _readonly_use(cmd, words):
            return deny(skill_gate_msg())
    for sub in inner:  # $(…) runs too, wherever the outer command was
        if skill_write_gate(sub, cwd, _place=worst):
            return deny(skill_gate_msg())
    return None


# ── restart guard ──────────────────────────────────────────────────────────────

RESTART_GUARD_MSG = (
    "Blocked: this is a NOVA run, and its agent is a child of nova-runner, so stopping or restarting "
    "NOVA's services from here would end this run. Finish the work and ask the owner to restart them."
)
SERVICE_STOPPERS = {"restart", "try-restart", "reload-or-restart", "try-reload-or-restart", "stop", "kill"}
NOVA_UNITS = ("nova", "nova.service", "nova-runner", "nova-runner.service")
SHELLS = {"bash", "sh", "fish", "zsh", "dash", "ksh"}
READS_COMMANDS = SHELLS | {"eval", "source", "."}  # what they are given is run


HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]+)'|\"([^\"\n]+)\"|([\w.-]+))")
WRITTEN = re.compile(r"(?:>>?|\btee(?:[ \t]+-a)?)[ \t]*([^\s;&|<>()]+)")


def _heredocs(command: str) -> tuple[str, list[str], list[tuple[str, str]]]:
    """Take here-document bodies out of a command: (the rest, [text that runs], [(file written, its text)]).

    A body is text for the command that reads it (`cat > notes.md <<EOF`), not a command. It still runs when
    the line that opens it names a shell (`bash <<EOF`, `cat <<EOF | sh`) or the command uses `eval`; its
    $(…) and `…` run when the end word is unquoted; and a body that never ends is no here-document at all."""
    command = command.replace("\\\n", "")  # a continued line is one line
    out: list[str] = []
    run: list[str] = []
    written: list[tuple[str, str]] = []
    waiting: list[tuple[str, bool, bool]] = []  # (end word, tabs stripped, end word quoted)
    i, n, quote, line_start = 0, len(command), "", 0
    while i < n:
        c = command[i]
        if quote:
            quote = "" if c == quote and (quote == "'" or command[i - 1] != "\\") else quote
        elif c in "'\"" and (i == 0 or command[i - 1] != "\\"):
            quote = c
        elif c == "#" and (i == 0 or command[i - 1] in " \t\n;&|("):  # a comment opens no here-document
            j = command.find("\n", i)
            j = n if j == -1 else j
            out.append(command[i:j])
            i = j
            continue
        elif c == "<" and command[i - 1:i] not in ("\\", "<") and (m := HEREDOC.match(command, i)):
            waiting.append((m.group(2) or m.group(3) or m.group(4), bool(m.group(1)), not m.group(4)))
            out.append(m.group(0))
            i = m.end()
            continue
        elif c == "\n" and waiting:
            line = "".join(out[line_start:])
            shell = any(os.path.basename(w) in READS_COMMANDS for w in re.split(r"[\s;&|()]+", line))
            targets = [t.strip("'\"") for t in WRITTEN.findall(line)]
            out.append(c)
            i += 1
            for end, tabs, quoted in waiting:
                lines: list[str] = []
                closed = False
                while i < n and not closed:
                    j = command.find("\n", i)
                    j = n if j == -1 else j
                    text = command[i:j]
                    i = min(j + 1, n)
                    closed = (text.lstrip("\t") if tabs else text) == end
                    if not closed:
                        lines.append(text)
                body = "\n".join(lines)
                if shell or not closed:  # `x=$((1<<2))` and the like: the lines after it are commands
                    run.append(body)
                    continue
                if not quoted:  # the shell fills in $(…) and `…`; quotes mean nothing in a body
                    run += _substitutions(body.replace("'", ""))[1]
                written += [(t, body) for t in targets or [""]]
            waiting = []
            line_start = len(out)
            continue
        if c == "\n" and not quote:
            line_start = len(out) + 1
        out.append(c)
        i += 1
    rest = "".join(out)
    if re.search(r"(?:^|[;&|(\n])[ \t]*eval[ \t]", rest):  # `eval "$x"` may run any of the text
        run += [body for _, body in written]
    return rest, run, written


def restart_guard(command: str) -> dict | None:
    """Inside a NOVA run, deny `systemctl restart|stop|kill` of NOVA's own services."""
    if not headless():
        return None
    command, bodies, written = _heredocs(command)
    outer, inner = _substitutions(command)
    inner += bodies
    for seg in (seg for line in outer.split("\n") for seg in _segments(line)) if written else ():
        first = next((w for w in seg if w not in ("sudo", "env", "exec", "time")), "")
        runs = os.path.basename(first) in READS_COMMANDS
        for target, body in written:  # a script written by a here-document, then run on a later line
            same = [w for w in seg if target and os.path.normpath(w) == os.path.normpath(target)]
            if same and (first in same or runs):
                inner.append(body)
    for seg in _segments(outer):
        names = {os.path.basename(w) for w in seg}
        for i, tok in enumerate(seg):
            if i and seg[i - 1] == "-c" and names.intersection(SHELLS):
                inner.append(tok)  # bash -c "systemctl …"
            if os.path.basename(tok) != "systemctl":
                continue
            rest = seg[i + 1:]
            if SERVICE_STOPPERS.intersection(rest) and any(
                    fnmatch.fnmatchcase(unit, word) for word in rest for unit in NOVA_UNITS):
                return deny(RESTART_GUARD_MSG)
    for sub in inner:
        if restart_guard(sub):
            return deny(RESTART_GUARD_MSG)
    return None


def skill_path_gate(tool_input: dict) -> dict | None:
    if nova_settings.setting("NOVA_SKILL_GATE", "1").lower() in ("0", "off", "false"):
        return None
    raw = tool_input.get("file_path") or tool_input.get("notebook_path") or tool_input.get("path") or ""
    if not raw:
        return None
    named = Path(os.path.normpath(os.path.expanduser(str(raw))))  # a linked skill is gated by its name too
    gated = _gated_dirs()
    gated += [d.resolve() for d in gated]
    if any(p == d or d in p.parents for p in (named, named.resolve()) for d in gated):
        return deny(skill_gate_msg())
    return None


# ── brain read gate (advisory reminders; see brain_read_lib.py) ───────────────

def brain_gate_on() -> bool:
    return nova_settings.brain_dir() is not None and \
        nova_settings.setting("BRAIN_GATE_MODE", "off").lower() in ("advisory", "enforce")


def brain_pre_tool(data: dict) -> dict | None:
    if not brain_gate_on():
        return None
    from brain_read_lib import gate_decision

    decision = gate_decision(data, str(data.get("tool_name") or ""), data.get("tool_input") or {})
    msg = decision.get("agent_message")
    if decision.get("permission") == "deny":
        return deny(msg or "Brain read gate")
    if msg and once_per(f"advised-{data.get('session_id')}"):
        return context("PreToolUse", msg)
    return None


def brain_post_tool(data: dict) -> None:
    if not brain_gate_on():
        return
    from brain_read_lib import update_state_from_output, update_state_from_tool

    update_state_from_tool(data, str(data.get("tool_name") or ""), data.get("tool_input") or {})
    if data.get("tool_response") is not None:
        update_state_from_output(data, data.get("tool_response"))


BRAIN_REMINDER = """MANDATORY brain read — every message (ai-knowledge-base rule).

Complete BEFORE substantive codebase work:
1. hot.md — injected at session start; read it in the vault if you need fresh detail
2. Memory search — memory_search (NOVA's memory tools) — every message including follow-ups
3. Repos/<repo>.md in the vault when the task names a repo

The gate is ADVISORY (non-blocking). Post the checklist in your first reply:
Brain: hot ✓ | Repos/<repo> ✓ | Memory ✓ (N hits)"""


# ── hooks ──────────────────────────────────────────────────────────────────────

def session_start(data: dict) -> dict | None:
    if brain_gate_on():
        from brain_read_lib import mark_session_hot

        mark_session_hot(data)  # hot.md arrives via memory-load / the runner preamble
    if headless():
        return None
    parts: list[str] = []
    try:
        brain = subprocess.run([sys.executable, str(HERE / "brain_context.py")], capture_output=True,
                               text=True, timeout=10).stdout.strip()
        if brain:
            parts.append(brain)
    except (OSError, subprocess.SubprocessError):
        pass
    today = _dt.date.today()
    if today.weekday() == 4 and once_per(f"dream-{today.isoformat()}"):
        parts.append("It's Friday — offer to run the `dream` skill (consolidate memory, audit skills, "
                     "check inventory drift): \"It's end-of-week — want me to run a dream cleanup pass?\"")
    return context("SessionStart", "\n\n".join(parts)) if parts else None


def _task_file(session: str) -> Path:
    return STATE_DIR / f"task-{re.sub(r'[^A-Za-z0-9_-]', '_', session)}.txt"


def save_task(data: dict) -> None:
    """Remember the latest prompt so the Jev command check knows what the work is."""
    prompt = str(data.get("prompt") or "").strip()
    if not prompt or prompt.startswith("<") or nova_settings.setting("JEV_GATE", "off") == "off":
        return
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        path = _task_file(str(data.get("session_id") or "unknown"))
        path.write_text(prompt[:4000])
        path.chmod(0o600)
    except OSError:
        pass


def current_task(data: dict) -> str:
    if headless():  # a NOVA run: the runner's prompt file; the ask is at the end
        try:
            import jevlib

            return jevlib.tail(jevlib.task_text(Path(os.environ["PROMPT_FILE"]).read_text()), 2000)
        except (KeyError, OSError):
            return ""
    try:
        return _task_file(str(data.get("session_id") or "unknown")).read_text()
    except OSError:
        return ""


def jev_command_check(data: dict, command: str) -> dict | None:
    if nova_settings.setting("JEV_GATE", "off") == "off":
        return None
    import jev_gate

    return jev_gate.check(command, current_task(data), str(data.get("cwd") or os.getcwd()),
                          str(data.get("session_id") or ""), headless())


def prompt_submit(data: dict) -> dict | None:
    save_task(data)
    if headless():
        return None
    prompt = str(data.get("prompt") or "")
    turn = None
    if nova_settings.setting("JEV_TURN", "off") != "off":
        try:
            import jev_turn  # relevant memory + skill hint from Jev (one request)

            turn = jev_turn.analyze(prompt, str(data.get("session_id") or ""))
        except Exception:
            turn = None
    if not brain_gate_on():
        if turn and turn["mode"] == "on" and turn["ok"]:
            text = jev_turn.context_text(turn, "")
            return context("UserPromptSubmit", text) if text else None
        return None
    from brain_read_lib import conversation_key, detect_repo_from_prompt, save_state, set_message_context

    st = set_message_context(data, prompt)
    repo = st.get("required_repo") or detect_repo_from_prompt(prompt)
    if turn and turn["mode"] == "on" and turn["ok"]:
        st["search"] = True  # Jev searched memory for this message (or judged it unnecessary)
        save_state(conversation_key(data), st)
        text = jev_turn.context_text(turn, repo)
        return context("UserPromptSubmit", text) if text else None
    msg = BRAIN_REMINDER + (f"\n\nLikely repo: {repo} — read Repos/{repo}.md before planning." if repo else "")
    return context("UserPromptSubmit", msg)


def format_on_edit(tool_input: dict) -> None:
    """Run pre-commit on the edited file when its repo has a .pre-commit-config.yaml."""
    raw = tool_input.get("file_path")
    if not raw:
        return
    path = Path(str(raw))
    for parent in path.parents:
        if (parent / ".pre-commit-config.yaml").exists():
            try:
                subprocess.run(["pre-commit", "run", "--files", str(path)], cwd=parent,
                               capture_output=True, timeout=60)
            except (OSError, subprocess.SubprocessError):
                pass
            return


def session_end(data: dict) -> None:
    """Record skill usage and queue a self-improvement review for substantial sessions."""
    if headless():
        return
    transcript = str(data.get("transcript_path") or "")
    if not transcript or not Path(transcript).is_file():
        return
    from transcript_stats import stats

    tool_count, skills_used, had_errors = stats(transcript)
    today = _dt.date.today().isoformat()
    token = nova_settings.token()
    for name in skills_used:
        skill_md = CLAUDE_HOME / "skills" / name / "SKILL.md"
        if skill_md.exists():
            text = skill_md.read_text()
            if "execution_stats:" in text:
                text = re.sub(r"(?m)^(\s+last_used:).*$", rf"\1 '{today}'", text, count=1)
                m = re.search(r"(?m)^(\s+use_count:)\s*(\d+)", text)
                if m:
                    text = text[: m.start()] + f"{m.group(1)} {int(m.group(2)) + 1}" + text[m.end():]
                skill_md.write_text(text)
        try:
            req = urllib.request.Request(
                f"{skills_url()}/api/skills/usage/{urllib.parse.quote(name, safe='')}/use",
                method="POST", headers={"X-Nova-Token": token} if token else {})
            urllib.request.urlopen(req, timeout=5).read()
        except Exception:
            pass
    try:
        import jev_review  # Jev's opinion (JEV_REVIEW); falls back to the 5-tools-or-errors rule

        queue_it = jev_review.should_review(transcript, tool_count, skills_used, had_errors,
                                            str(data.get("session_id") or ""))
    except Exception:
        queue_it = tool_count >= 5 or had_errors
    try:
        _task_file(str(data.get("session_id") or "unknown")).unlink(missing_ok=True)
    except OSError:
        pass
    if queue_it:
        queue = nova_settings.review_queue()
        queue.mkdir(parents=True, exist_ok=True)
        sid = str(data.get("session_id") or "unknown")
        (queue / f"{sid}.json").write_text(json.dumps({
            "session_id": sid, "tool_count": tool_count, "skills_used": skills_used,
            "had_errors": had_errors, "transcript_path": transcript,
            "detected_at": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }, indent=2))


def main(argv: list[str]) -> int:
    hook = argv[0] if argv else ""
    try:
        data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        data = {}
    load_env()
    tool_input = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    try:
        if hook == "session-start":
            out(session_start(data))
        elif hook == "prompt-submit":
            out(prompt_submit(data))
        elif hook == "pre-bash":
            command = str(tool_input.get("command") or "")
            out(skill_write_gate(command, str(data.get("cwd") or "")) or restart_guard(command)
                or jev_command_check(data, command))
        elif hook == "pre-edit":
            out(skill_path_gate(tool_input))
        elif hook == "pre-tool":
            out(brain_pre_tool(data))
        elif hook == "post-tool":
            brain_post_tool(data)
            if data.get("tool_name") in ("Edit", "Write", "MultiEdit"):
                format_on_edit(tool_input)
        elif hook == "session-end":
            session_end(data)
    except Exception as exc:  # never break the session
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            with (STATE_DIR / "errors.log").open("a") as fh:
                fh.write(f"{_dt.datetime.now().isoformat()} {hook}: {exc!r}\n")
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
