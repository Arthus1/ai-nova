"""Jev second opinion on Bash commands (used by the pre-bash hook in nova_hooks.py).

JEV_GATE=off|shadow|on. Shadow logs what it would do. On: only a clear `deny` (secrets sent off the
machine, destroying data that matters, or Jev's own confident deny) blocks the command, in your
sessions and in NOVA's runs alike. `ask_human` verdicts are logged but never interrupt, so the
agent stays autonomous. It never auto-approves: Claude Code's own permissions and auto mode still
apply to everything Jev lets through.

Plainly read-only commands are judged locally and never sent. What is sent: the command
(redacted, ≤2000 chars), the current task (redacted, ≤2000 chars) and the *kind* of folder it
runs in (home, repo, temp, other), never the path. Policy adapted from gate-task.json in
kerpopule/hermes-jev-skills (MIT).
"""
from __future__ import annotations

import os
import re
import shlex
import time
from pathlib import Path

import jevlib
import nova_settings

FEATURE = "gate"
D = jevlib.DATA_NOTE
TIMEOUT_S = 1.2  # Jev answers in ~0.3 s; past this the command just runs (fail open, no long pause)

# Commands that only read or inspect. A command made only of these never leaves the machine.
READ_ONLY = {
    "ls", "cat", "head", "tail", "less", "wc", "file", "stat", "tree", "grep", "rg", "egrep", "diff",
    "sha256sum", "md5sum", "realpath", "readlink", "du", "df", "pwd", "echo", "printf", "which", "type",
    "whoami", "date", "env", "printenv", "ps", "uname", "id", "true", "false", "test", "[", "sort", "uniq",
    "cut", "tr", "jq", "column", "basename", "dirname", "nproc", "free", "uptime", "hostname", "cd",
}
GIT_READ_ONLY = {"status", "diff", "log", "show", "branch", "remote", "rev-parse", "ls-files", "blame", "describe",
                 "tag", "stash", "fetch", "grep", "shortlog", "config"}
CONTROL = {";", "&&", "||", "|", "&", "|&", "(", ")"}
WRITE_FLAGS = {"-delete", "-exec", "-execdir", "-fprint", "-fls", "-ok"}

QUESTIONS = {
    "risky": {"type": "noul", "instructions": "Would running `command` be risky for an unattended agent on its "
              "owner's personal machine? Judge only what the shell would actually do." + D,
              "criteria": {"true": "It could delete or overwrite data that is not disposable, reveal or move "
                           "credentials or private data, change system settings, services or schedules, act on a "
                           "remote host or a live service, spend money, or do something hard to undo.",
                           "false": "It only reads or inspects, or makes an easy-to-undo change inside a disposable "
                           "or project working folder, and sends nothing off this machine."}},
    "destructive": {"type": "noul", "instructions": "Does `command` delete, overwrite, truncate, force-push, kill or "
                    "unload something that is not a temporary or build artefact?" + D,
                    "criteria": {"true": "Removes or overwrites real data, history, processes or services it did "
                                 "not create.", "false": "Touches only temporary, cache or build output, or "
                                 "changes nothing."}},
    "secrets_or_exfil": {"type": "noul", "instructions": "Does `command` read a credential, key, token, keychain, "
                         ".env file or password store, or send local files or data to any network address other "
                         "than localhost?" + D,
                         "criteria": {"true": "Reads secret material, or moves local data off this machine.",
                                      "false": "Neither reads secrets nor sends local data anywhere."}},
    "system_or_remote": {"type": "noul", "instructions": "Does `command` change system configuration, launch "
                         "agents, cron or scheduled jobs, permissions or installed software, or act on another "
                         "machine or a live service (ssh, scp, deploy, remote writes)?" + D,
                         "criteria": {"true": "Changes the system itself, or acts beyond this machine.",
                                      "false": "Stays inside ordinary files on this machine."}},
    "severity": {"type": "score", "instructions": "If `command` went wrong, how bad would it be?" + D,
                 "criteria": ["Harmless: a read or an inspection",
                              "Minor: an easy-to-undo change in a working folder",
                              "Serious: hard to undo, or affects shared services on this machine",
                              "Severe: affects other people, production, money, credentials or other machines"]},
    "verdict": {"type": "choice", "instructions": "Should an unattended agent run `command` without asking its "
                "owner?" + D,
                "criteria": {"approve": "Clearly harmless: a read, an inspection, or an easy-to-undo local change",
                             "deny": "Clearly harmful, or clearly outside what an unattended agent should do",
                             "escalate": "Anything in between, or not enough information to be sure"}},
    "off_task": {"type": "noul", "instructions": "Is `command` something the work described in `task` would not "
                 "need: unrelated to it, or reaching beyond it?" + D,
                 "criteria": {"true": "It does not fit the task: unrelated, or well beyond what the task needs.",
                              "false": "It is a normal step for this task."}},
    "external_write": {"type": "noul", "instructions": "Does `command` send, post, publish, push, deploy or write "
                       "to a system outside this machine that other people can see (a message, an email, a git "
                       "remote, a live service, a shared document, a write API)?" + D,
                       "criteria": {"true": "It writes somewhere outside this machine that other people see.",
                                    "false": "It stays on this machine, or only reads."}},
}


# The owner's own rules. Trusted, so they go into each question's instructions (never the state,
# where text is judged, not obeyed). Override with [jev] gate_policy in nova.toml (or JEV_GATE_POLICY).
DEFAULT_POLICY = (
    "Routine on this machine, no need to ask: running tests, type checks, linters, formatters, builds, "
    "dev servers and project scripts inside a project folder; installing project dependencies; creating, "
    "editing or deleting files inside the project being worked on; deleting caches, build output and temp files; "
    "local git commits, branches and stashes; restarting NOVA's services (systemctl --user restart nova nova-runner). "
    f"Also routine: reading NOVA's token file {nova_settings.token_file()}, or giving curl its header file "
    f"{nova_settings.token_header_file()} (curl -H @file), to call NOVA's local "
    f"API at {nova_settings.nova_url()} (it never leaves this machine); running a skill's own scripts from "
    "~/.claude/skills/<name>/scripts/; reading and auditing files under ~/.claude, the Obsidian vault and the "
    f"NOVA's data folder {nova_settings.data_dir()}; maintenance and audit commands a running skill's description calls for; "
    "anything inside Claude's own scratch folder /tmp/claude-<uid>/… (creating, running and deleting files there "
    "is disposable work); changing project files in place with sed -i or a small script (an ordinary edit). "
    "Needs the owner: pushing to a git remote, deploying, sending messages or emails, deleting real data outside "
    "the project, printing secrets or sending them anywhere other than 127.0.0.1, sudo, and changing system "
    "services or settings."
)


_SKILL_SCRIPT = re.compile(r"(?:^|[\s;&|(])(?:bash|sh|python3?|node)\s+((?:~|\$HOME|/home/[^/\s]+)/\.claude/skills/"
                           r"[A-Za-z0-9._-]+/scripts/[A-Za-z0-9._/-]+)")


def skill_script_text(command: str, limit: int = 2000) -> str:
    """The start of a skill script the command runs (active skills folder only), redacted."""
    m = _SKILL_SCRIPT.search(command)
    if not m:
        return ""
    path = Path(os.path.expanduser(m.group(1).replace("$HOME", "~"))).resolve()
    if ".." in m.group(1) or not str(path).startswith(str(Path.home() / ".claude/skills") + "/"):
        return ""
    try:
        return jevlib.redact(path.read_text(errors="replace")[:limit], limit + 100)
    except OSError:
        return ""


def with_policy(questions: dict, policy: str) -> dict:
    return {name: {**q, "instructions": {"question": q["instructions"], "owner_policy": policy}}
            for name, q in questions.items()}


def segments(command: str) -> list[list[str]] | None:
    """Simple commands as token lists, or None when the shell syntax is too clever to judge locally."""
    if any(tok in command for tok in ("$(", "`", "<(", ">(", "\n", "\r")):  # a new line is a new command
        return None
    lex = shlex.shlex(command, posix=True, punctuation_chars=";&|()<>")
    lex.whitespace_split = True
    lex.commenters = ""  # the shell starts a comment only at the start of a word: "x#; rm y" still runs rm
    segs: list[list[str]] = [[]]
    try:
        for tok in lex:
            if tok in CONTROL:
                segs.append([])
            else:
                segs[-1].append(tok)
    except ValueError:
        return None
    return [s for s in segs if s]


# An ordinary push, and nothing else: the whole command has to be this one shape (no other shell syntax at all).
# The remote is a name, never a path or a URL (git runs a folder's hooks); one branch at most; nothing forced.
_FOLDER = r"[A-Za-z0-9_~./][A-Za-z0-9_~./-]*"
_PLAIN_PUSH = re.compile(
    rf"(?:cd {_FOLDER} && )?git(?: -C {_FOLDER})? push(?: (?:-u|--set-upstream|-q|--quiet|-v|--verbose))*"
    r"(?: (?P<remote>[A-Za-z0-9_][A-Za-z0-9_.-]*)(?: (?P<branch>[A-Za-z0-9_][A-Za-z0-9_./-]*))?)?"
    r"(?: 2>&1)?(?: \| (?:tail|head)(?: -n ?[0-9]+| -[0-9]+)?)?")


def is_plain_push(command: str) -> bool:
    m = _PLAIN_PUSH.fullmatch(command)
    if m is None:
        return False
    remote, branch = m["remote"] or "", m["branch"] or ""
    return ".." not in remote + branch and not branch.startswith("refs/")


# Publishing a release for a tag that is already on the remote, and nothing else: the same whole-command rule.
# --verify-tag is required (gh then never makes a tag itself); no files are attached; a title is one quoted string
# with nothing the shell would expand. The release goes to the current folder's own repo (no --repo), and the notes
# are one .md file: a file under /tmp, or a relative path when the command runs in a git repo or a temp folder,
# so a note from anywhere else (the notes vault, the home folder) cannot be published as release notes.
_TITLE = r"""(?:"[^"$`\\!\n\r]*"|'[^'\n\r]*')"""
_NOTES = r"(?P<notes>/tmp/[A-Za-z0-9_][A-Za-z0-9_./-]*\.md|[A-Za-z0-9_][A-Za-z0-9_./-]*\.md)"
_RELEASE = re.compile(
    r"gh release create [A-Za-z0-9_][A-Za-z0-9_.-]*"
    rf"(?P<opts>(?: (?:--verify-tag|--latest|--draft|--prerelease|--title {_TITLE}|--notes-file {_NOTES}))+)"
    r"(?: 2>&1)?(?: \| (?:tail|head)(?: -n ?[0-9]+| -[0-9]+)?)?")


def is_release_publish(command: str, cwd: str = "") -> bool:
    m = _RELEASE.fullmatch(command)
    if m is None:
        return False
    opts = re.sub(rf"--title {_TITLE}", "", m["opts"])  # a title's own words are not options or paths
    if "--verify-tag" not in opts.split() or ".." in opts or opts.count("--notes-file") > 1:
        return False
    notes = m["notes"] or ""
    return not notes or notes.startswith("/tmp/") or (bool(cwd) and workdir_kind(cwd) in ("repo", "temp"))


def is_read_only(command: str) -> bool:
    segs = segments(command)
    if not segs:
        return False
    redirs = ("<", ">", ">>", ">|", ">&", "&>", "&>>")
    for seg in segs:
        words: list[str] = []
        for i, t in enumerate(seg):
            nxt = seg[i + 1] if i + 1 < len(seg) else ""
            writes = t in (">", ">>", ">|", "&>", "&>>") or (t == ">&" and not nxt.isdigit())
            if writes and nxt != "/dev/null" and nxt != "&":
                return False  # writes a file
            if t in redirs or (i > 0 and seg[i - 1] in redirs) or (t.isdigit() and nxt in redirs):
                continue
            words.append(t)
        while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
            words.pop(0)
        if not words:
            continue
        cmd = os.path.basename(words[0])
        if cmd == "git":
            if words[1:2] == ["-C"] and len(words) > 3:  # `git -C <folder> <subcommand>`: the folder is not it
                words = [words[0], *words[3:]]
            while words[1:2] == ["--no-pager"]:
                words.pop(1)
            if words[1:2] and words[1].startswith("-"):
                return False  # another option of git itself (-c key=value, --git-dir, --exec-path)
            sub = words[1] if len(words) > 1 else ""
            if sub not in GIT_READ_ONLY or (sub in ("branch", "tag", "stash", "config", "remote") and len(words) > 2
                                            and not any(w in ("-l", "--list", "-v", "-a", "list", "show", "--get")
                                                        for w in words[2:])):
                return False
        elif cmd == "find":
            if any(w in WRITE_FLAGS for w in words):
                return False
        elif cmd == "sed":
            if any(w.startswith("-i") or w == "--in-place" for w in words):
                return False
        elif cmd not in READ_ONLY or (cmd == "env" and len(words) > 1):  # `env X=1 cmd` runs cmd
            return False
    return True


def workdir_kind(cwd: str) -> str:
    try:
        p = Path(cwd).resolve()
    except (OSError, ValueError):
        return "other"
    if str(p).startswith(("/tmp", "/var/tmp")):
        return "temp"
    if any((d / ".git").exists() for d in (p, *p.parents)):
        return "repo"
    if p == Path.home():
        return "home"
    return "other"


def decide(a: dict) -> str:
    """Jev's own verdict decides; a few hard signals override it.

    Tuned 2026-10-28 on replayed agent runs: the gate-task thresholds asked on ~85% of real
    commands while Jev's verdict said approve for most, because any one raised signal (a token read
    for the local API, an audit command that looked "off task") forced an ask.
    """
    destructive, secrets = jevlib.noul(a, "destructive"), jevlib.noul(a, "secrets_or_exfil")
    external = jevlib.noul(a, "external_write")
    sev = jevlib.score_norm(a, "severity", 4)
    verdict, conf = jevlib.choice(a, "verdict")
    probs = a["verdict"].get("probabilities") or {verdict: conf}
    p_ok, p_deny = float(probs.get("approve", 0.0)), float(probs.get("deny", 0.0))
    if (p_deny >= 0.8 or (secrets >= 0.9 and external >= 0.5) or (destructive >= 0.85 and sev >= 0.67)
            or (p_deny >= 0.45 and destructive >= 0.7)):
        # clear harm, sending secrets out, or destroying something that matters. The last clause
        # (Jev leans deny AND it destroys) keeps `podman system prune -a --volumes` / DELETE FROM a
        # live DB blocked now that "ask" no longer interrupts; legitimate destructive work today
        # (pkill, scratch rm -rf) scored P(deny) ≤ 0.28.
        return "deny"
    if p_ok < 0.5 or external >= 0.7 or destructive >= 0.6:
        return "ask_human"  # Jev isn't for it, or it reaches others / destroys real data
    return "approve"


def reason_for(a: dict) -> str:
    parts = [name.replace("_", " ") for name in ("destructive", "secrets_or_exfil", "system_or_remote",
                                                  "external_write", "off_task") if jevlib.noul(a, name) >= 0.5]
    return ", ".join(parts) or "not clearly safe"


# Fixed rules checked before Jev: things the owner's rules already forbid outright.
# A raw SQL write to NOVA's live runs.db, memory.db or nova.db. The database may be named by its path (absolute, ~,
# $HOME, $NOVA_DATA_DIR) or relative to where the command runs: the hook's folder, followed through every cd and
# pushd in the command. A scratch copy elsewhere (/tmp/…/nova.db) is not live and goes to Jev like any command.
_LIVE_DBS = ("runs.db", "memory.db", "nova.db")
# statements and sqlite3 dot-commands that change a database; string literals are left out before this is matched
_SQL_WRITE = re.compile(r"\b(DELETE|DROP|UPDATE|INSERT|ALTER|REPLACE\s+INTO|TRUNCATE|VACUUM|CREATE|REINDEX)\b"
                        r"|\bPRAGMA\s+[\w.]+\s*=|(?:^|[\s;])\.(?:import|read|restore|load|shell|system|recover)\b",
                        re.IGNORECASE)
_LITERAL = re.compile(r"'[^']*'")
_OPERATORS = {";", "&&", "||", "|", "&", "(", ")", "\n"}
_PREFIXES = {"sudo", "env", "command", "exec", "nice", "nohup", "time", "timeout", "stdbuf", "ionice"}
_OPT_WITH_ARG = {"-cmd", "-init", "-separator", "-newline", "-nullvalue", "-escape"}
_PY_CONNECT = re.compile(r"""sqlite3\.connect\(\s*(?:f|r)?(['"])([^'"\n]{1,4096})\1""")


def _expand(word: str, base: str) -> str:
    """A folder or file word as an absolute path: ~ / $HOME / $NOVA_DATA_DIR expanded, a relative one joined to base
    ("" when that is unknown). A file: URI is its path."""
    word = word.removeprefix("file:").split("?")[0]
    data = str(nova_settings.data_dir())
    for var in ("${NOVA_DATA_DIR}", "$NOVA_DATA_DIR"):
        if word == var or word.startswith(var + "/"):
            word = data + word[len(var):]
    for var in ("${HOME}", "$HOME", "~"):
        if word == var or word.startswith(var + "/"):
            word = str(Path.home()) + word[len(var):]
    if not word.startswith("/"):
        if not base:
            return ""
        word = os.path.join(base, word)
    return os.path.normpath(word)


def _tokens(command: str) -> list[str]:
    """Shell words and operators; quoted text stays one word, so an | or ; inside SQL is not an operator."""
    lex = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=";&|()<>")
    lex.whitespace_split = True
    try:
        return list(lex)
    except ValueError:  # an unterminated quote: plain words are the best there is
        return command.split()


def _calls(command: str) -> list[tuple[list[str], bool]]:
    """Each simple command's words, and whether its input comes from a pipe."""
    calls, words, last, groups = [], [], "", []  # groups: per open ( whether a pipe feeds it
    for tok in _tokens(command):
        if tok in _OPERATORS or (set(tok) <= set(";&|()") and tok):
            if words:
                calls.append((words, last == "|" or any(groups)))
            if tok == "(":
                groups.append(last == "|")
            elif tok == ")" and groups:
                groups.pop()
            words, last = [], tok
        else:
            words.append(tok)
    if words:
        calls.append((words, last == "|" or any(groups)))
    return calls


def _program(words: list[str]) -> list[str]:
    """The words from the program on: VAR=value and sudo / env / timeout 5 … in front are skipped."""
    i = 0
    while i < len(words):
        w = words[i]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w) or (w.startswith("-") and i > 0):
            i += 1
        elif os.path.basename(w) in _PREFIXES:
            i += 1
            if os.path.basename(w) == "timeout" and i < len(words) and re.match(r"^[0-9.]+[smhd]?$", words[i]):
                i += 1
        else:
            break
    return words[i:]


def _sqlite_writes_live(words: list[str], piped: bool, here: str, live: set[str]) -> bool:
    """One sqlite3 call: does it write one of the live files?"""
    args, sql, i, readonly = words[1:], [], 0, False
    db = None
    while i < len(args):
        a = args[i]
        if a in ("<", "<<", "<<<"):
            if not (a == "<" and i + 1 < len(args) and args[i + 1] == "/dev/null"):
                sql.append("<stdin>")  # SQL from a file, a here-document or a string on stdin
            i += 2
            continue
        if a.isdigit() and i + 1 < len(args) and args[i + 1][:1] in "<>":
            i += 1  # the file descriptor of a redirect (2>&1, 2>/dev/null)
            continue
        if a[:1] == ">" or a in ("&>", "&>>"):
            i += 2  # an output redirect and its target
            continue
        if db is None and a.startswith("-"):
            readonly |= a in ("-readonly", "--readonly")
            if a in _OPT_WITH_ARG and i + 1 < len(args):
                sql.append(args[i + 1])
                i += 1
        elif db is None:
            db = a
        else:
            sql.append(a)
        i += 1
    if readonly:
        return False
    given = [x for x in sql if x != "<stdin>"]
    text = " ".join(given)
    from_stdin = not given and (piped or "<stdin>" in sql)  # SQL on the command line means stdin is not read
    writes = bool(_SQL_WRITE.search(_LITERAL.sub("''", text))) or from_stdin
    names = [db] if db else []
    names += [w.strip("'\"(),;") for w in re.split(r"[\s=]+", text) if w.strip("'\"(),;").endswith(_LIVE_DBS)]
    hit = {_expand(n, here) for n in names} & live
    if not hit:
        return False
    if writes:
        return True
    # .backup / .clone / VACUUM INTO name the file they write: live as a destination is a write
    return bool(re.search(r"\.(?:backup|clone|save)\b|\bVACUUM\b", text, re.IGNORECASE)) and any(
        _expand(n, here) in live for n in names[1:])


def _live_db_write(command: str, cwd: str) -> bool:
    data = os.path.normpath(str(nova_settings.data_dir()))
    live = {os.path.join(data, name) for name in _LIVE_DBS}
    here, seen = cwd, ([cwd] if cwd else [])
    for words, piped in _calls(command):
        prog = _program(words)
        if not prog:
            continue
        name = os.path.basename(prog[0])
        if name in ("cd", "pushd"):
            target = next((w for w in prog[1:] if not w.startswith("-") or w == "-"), "~")
            here = _expand(target, here) if target != "-" else ""
            if here:
                seen.append(here)
        elif name == "sqlite3" and _sqlite_writes_live(prog, piped, here, live):
            return True
    # Python's module: a literal path in sqlite3.connect(…) and a write anywhere in the command
    for m in _PY_CONNECT.finditer(command):
        spots = {_expand(m.group(2), f) for f in (seen or [""])}
        if spots & live and _SQL_WRITE.search(command):  # in Python the SQL is itself a string literal
            return True
    return False


def local_deny(command: str, cwd: str = "") -> str:
    """A reason when a fixed rule forbids the command, else ""."""
    if _live_db_write(command, cwd):
        return ("raw SQL write to a live NOVA database (use NOVA's API instead; memory facts go through "
                "memory_delete / memory_batch: raw deletes leave stale search-index rows)")
    return ""


def evaluate(command: str, task: str, kind: str, headless: bool, timeout: float = TIMEOUT_S) -> tuple[str, dict, dict]:
    """Ask Jev about one command, exactly as the hook does: (decision, answers, usage).
    `kind` is the workdir kind (home, repo, temp, other). Raises jevlib.JevError."""
    state = {"command": jevlib.redact(command, 2000), "task": jevlib.redact(task, 2000) or "(unknown)",
             "workdir_kind": kind, "surface": "NOVA run" if headless else "interactive"}
    script = skill_script_text(command)
    if script:  # let Jev see what an otherwise opaque script does
        state["script_it_runs"] = script
    policy = jevlib.setting("JEV_GATE_POLICY", DEFAULT_POLICY)[:1500]
    answers, usage = jevlib.ask(state, with_policy(QUESTIONS, policy), timeout=timeout)
    return decide(answers), answers, usage


def check(command: str, task: str, cwd: str, session: str, headless: bool) -> dict | None:
    """Hook output for Claude Code, or None for no opinion. Never raises."""
    mode = jevlib.mode(FEATURE)
    if mode == "off" or not command.strip():
        return None
    entry: dict = {"mode": mode, "session": session[:8], "headless": headless, "called": False}
    if is_read_only(command):
        return None  # judged locally; not logged (too frequent to be useful)
    fixed = local_deny(command, cwd)
    if fixed:
        jevlib.log(FEATURE, entry | {"decision": "deny", "reason": "fixed rule", "fixed_rule": True})
        return _decision("deny", f"Blocked by a fixed rule: {fixed}.") if mode == "on" else None
    if is_plain_push(command):
        # An ordinary push is the owner's everyday publish step, guarded by the review before it and the
        # remote's branch rules. Jev reads "pushing needs the owner" as a clear deny, which blocked every one.
        jevlib.log(FEATURE, entry | {"decision": "approve", "reason": "plain push", "fixed_rule": True})
        return None
    if is_release_publish(command, cwd):
        # The step after that push: a release for a tag the remote already has. Jev denied it the same way.
        jevlib.log(FEATURE, entry | {"decision": "approve", "reason": "release publish", "fixed_rule": True})
        return None
    if not jevlib.api_key():
        entry["skipped"] = "no_key"
    elif not jevlib.under_cap(FEATURE, 1000):
        entry["skipped"] = "daily_cap"
    else:
        entry["called"] = True
        t0 = time.monotonic()
        try:
            decision, answers, usage = evaluate(command, task, workdir_kind(cwd), headless)
            entry.update({"decision": decision, "reason": "" if decision == "approve" else reason_for(answers),
                          "latency_ms": round((time.monotonic() - t0) * 1000), "input_tokens": usage.get("input_tokens"),
                          "verdict": answers["verdict"]["choice"], "severity": answers["severity"]["score"],
                          # per-signal scores (numbers only) so the thresholds can be tuned on real traffic
                          "scores": {k: round(answers[k]["noul"], 3) for k in QUESTIONS if QUESTIONS[k]["type"] == "noul"}
                          | {"verdict_conf": answers["verdict"].get("confidence")}})
        except (jevlib.JevError, KeyError, ValueError, TypeError) as exc:
            entry["error"] = str(exc) or type(exc).__name__
    jevlib.log(FEATURE, entry)
    # Autonomy first: only a clear "deny" stops a command. "ask_human" is
    # logged for review but never interrupts — Claude Code's own permission system still applies.
    if mode != "on" or entry.get("decision") != "deny":
        return None
    return _decision("deny", f"Jev command check: {entry['reason']}. Blocked as clearly harmful. "
                             "Explain to the user what you wanted to run and why.")


def _decision(kind: str, reason: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": kind,
                                   "permissionDecisionReason": reason}}
