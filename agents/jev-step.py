#!/usr/bin/env python3
"""After a coding cycle: continue, retry, verify, escalate or complete.

    python3 scripts/jev-step.py --task "add CSV export to the Runs page" \\
        --run "npm test" --run "npx tsc --noEmit" --scope "src/**" --model sonnet --attempt 1

Deterministic facts decide first: the checks you pass with --run are executed, `git diff`
is read, and failing checks, out-of-scope files, an empty diff or security-sensitive paths
settle the answer without Jev. Jev only judges what the toolchain cannot: is the behaviour
actually implemented, does the diff stay in scope, and what next. It never says `complete`
over a failed or missing check. If Jev is unavailable the answer is `verify` (check it
yourself). Prints one JSON object; exit code 0 always.

Sent to Jev (only when the rules don't settle it): the task, the diff summary, the first 2400
characters of the diff itself (redacted; --no-diff to skip), the last lines of each check and
your --notes. Logged locally: decisions and scores only, never code or text.

Escalation is one model at a time: haiku → sonnet → opus → a person.
Policy adapted from loop-step.json in kerpopule/hermes-jev-skills (MIT).
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import jevlib  # noqa: E402

FEATURE = "step"
NEXT_MODEL = {"haiku": "sonnet", "sonnet": "opus", "opus": "person"}
SECURITY_PATH = re.compile(
    r"(?i)(auth|secret|token|credential|passw|permission|crypt|payment|\.env\b|key(s)?[._/-]|security|ssh)")
D = jevlib.DATA_NOTE

QUESTIONS = {
    "implemented": {
        "type": "noul",
        "instructions": "Does the evidence (`diff`, `diff_stat`, `checks`, `notes`) show that the behaviour asked for in "
        "`task` is actually implemented, not just started or claimed?" + D,
        "criteria": {"true": "The requested behaviour is implemented and the evidence shows it.",
                     "false": "It is missing, partial, or only claimed."},
    },
    "in_scope": {
        "type": "noul",
        "instructions": "Do the changes in `diff_stat` stay within what `task` asked for, without unrelated "
        "rewrites or extra features?" + D,
        "criteria": {"true": "The changes match the requested scope.",
                     "false": "The changes go beyond or beside what was asked."},
    },
    "next": {
        "type": "choice",
        "instructions": "Given `task` and the evidence, what should happen next?" + D,
        "criteria": {
            "complete": "The work is done and verified; nothing is left",
            "continue": "Progress is real and the same model should keep going",
            "retry_differently": "This attempt went the wrong way; start the step again with a different approach",
            "needs_stronger_model": "The model is stuck or out of its depth: repeated failed attempts, or design "
            "uncertainty it cannot resolve",
            "needs_person": "Only a person can unblock it: a decision, access, a key or money",
            "other": "None of these fits",
        },
    },
}


def git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


ARTEFACT = re.compile(r"(^|/)(__pycache__|\.pytest_cache|\.mypy_cache|\.ruff_cache|node_modules|\.venv|dist|build"
                      r"|coverage|\.next|\.turbo)(/|$)|\.(pyc|pyo|tsbuildinfo)$|\.egg-info(/|$)")


def changed_files(base: str) -> list[str]:
    """Changed and new files, minus caches and build output the checks themselves create."""
    tracked = git("diff", "--name-only", base).split()
    untracked = git("ls-files", "--others", "--exclude-standard").split()
    return sorted(p for p in set(tracked + untracked) if not ARTEFACT.search(p))


def _file_hash(path: str) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return "missing"


def _snapshot_path(name: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", name)[:80] or "default"
    return jevlib.data_dir() / "jev" / "snapshots" / f"{safe}.json"


def take_snapshot(name: str, base: str) -> dict:
    """Record the working tree's already-changed files, so later checks judge only this task's changes."""
    snap = {f: _file_hash(f) for f in changed_files(base)}
    path = _snapshot_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"cwd": str(Path.cwd()), "files": snap}))
    return {"snapshot": name, "already_changed": len(snap), "path": str(path)}


def changed_since(name: str, base: str) -> list[str] | None:
    """Files changed since the snapshot (new, or with different content), or None if there is no snapshot."""
    try:
        snap = json.loads(_snapshot_path(name).read_text())["files"]
    except (OSError, ValueError, KeyError):
        return None
    return [f for f in changed_files(base) if snap.get(f) != _file_hash(f)]


def run_checks(commands: list[str], timeout: int) -> list[dict]:
    results = []
    for cmd in commands:
        t0 = time.monotonic()
        try:
            proc = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
            code, output = proc.returncode, (proc.stdout + proc.stderr)
        except subprocess.TimeoutExpired:
            code, output = 124, f"timed out after {timeout}s"
        lines = output.strip().splitlines()
        results.append({"command": cmd, "exit": code, "seconds": round(time.monotonic() - t0, 1),
                        "tail": "\n".join(lines[-15:])})
    return results


def failure_signature(checks: list[dict]) -> str:
    failed = [f"{c['command']}:{c['exit']}:{c['tail'][-300:]}" for c in checks if c["exit"] != 0]
    return hashlib.sha256("\n".join(failed).encode()).hexdigest()[:16] if failed else ""


def remember_failure(task: str, signature: str) -> bool:
    """True when this task failed the same way last time."""
    path = jevlib.data_dir() / "jev" / "step-state.json"
    key = hashlib.sha256(task.encode()).hexdigest()[:16]
    try:
        state = json.loads(path.read_text()) if path.exists() else {}
    except (OSError, ValueError):
        state = {}
    repeated = bool(signature) and state.get(key) == signature
    state[key] = signature
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state))
    except OSError:
        pass
    return repeated


def pre_rules(f: dict) -> tuple[str, str] | None:
    """Facts that settle the answer without asking Jev."""
    if f["checks_failed"] and (f["attempt"] >= 2 or f["same_failure_repeated"]):
        return "escalate", "checks still failing after a previous attempt"
    if f["checks_failed"]:
        return "retry", f"{f['checks_failed']} check(s) failed"
    if f["out_of_scope"]:
        return "retry", f"files outside --scope changed: {', '.join(f['out_of_scope'][:5])}"
    if f["expects_changes"] and not f["changed_files"]:
        return "continue", "no changes yet"
    if f["security_changed"] and f["model"] in ("haiku", "sonnet"):
        return "escalate", "security-sensitive files changed on a smaller model"
    return None


def jev_rules(a: dict) -> tuple[str, str]:
    nxt, conf = jevlib.choice(a, "next")
    implemented, in_scope = jevlib.noul(a, "implemented"), jevlib.noul(a, "in_scope")
    if nxt in ("needs_stronger_model", "needs_person") and conf >= 0.6:
        return "escalate", f"Jev: {nxt}"
    if implemented >= 0.8 and in_scope >= 0.8 and nxt == "complete" and conf >= 0.6:
        return "complete", "implemented, in scope, checks pass"
    if (nxt == "retry_differently" and conf >= 0.6) or in_scope < 0.3:
        if implemented < 0.5:
            return "retry", "Jev: the change does not do what the task asks (passing checks may not test it)"
        return "retry", "Jev: changes go beyond the task" if in_scope < 0.3 else "Jev: this approach went the wrong way"
    if implemented < 0.5 and nxt == "continue":
        return "continue", "not implemented yet"
    return "verify", "not clear-cut: check it yourself"


def step(task: str, commands: list[str], scopes: list[str], model: str, attempt: int,
         expects_changes: bool, notes: str, base: str, timeout: int, send_diff: bool = True,
         since: str = "") -> dict:
    checks = run_checks(commands, timeout)
    files = changed_since(since, base) if since else None
    if files is None:  # no snapshot: everything uncommitted counts
        files = changed_files(base)
    facts = {
        "attempt": attempt,
        "model": model,
        "checks_run": len(checks),
        "checks_failed": sum(1 for c in checks if c["exit"] != 0),
        "changed_files": files,
        "out_of_scope": [p for p in files if scopes and not any(fnmatch.fnmatch(p, s) for s in scopes)],
        "security_changed": any(SECURITY_PATH.search(p) for p in files),
        "expects_changes": expects_changes,
        "same_failure_repeated": remember_failure(task, failure_signature(checks)),
    }
    decided_by, entry = "rules", {"mode": "on", "called": False}
    ruled = pre_rules(facts)
    if ruled:
        decision, reason = ruled
    else:
        state = {
            "task": jevlib.redact(task),
            "diff_stat": jevlib.tail(git("diff", "--stat", base, "--", *files) if files else "", 1500)
            or "(no tracked changes)",
            "checks": jevlib.redact("\n\n".join(f"$ {c['command']}  → exit {c['exit']}\n{c['tail']}" for c in checks)
                                    or "(no checks were run)", 2500),
            "notes": jevlib.redact(notes, 1000) or "(none)",
        }
        if send_diff:  # the code itself, capped and redacted, so Jev can see whether it does the task
            state["diff"] = jevlib.redact(git("diff", "--unified=2", base, "--", *files)[:2400], 2400) or "(none)"
        try:
            entry["called"] = True
            answers, usage = jevlib.ask(state, QUESTIONS, timeout=6.0)
            decision, reason = jev_rules(answers)
            decided_by = "jev"
            entry.update({"input_tokens": usage.get("input_tokens"),
                          "implemented": answers["implemented"]["noul"], "in_scope": answers["in_scope"]["noul"],
                          "next": answers["next"]["choice"], "next_confidence": answers["next"].get("confidence")})
        except (jevlib.JevError, KeyError, ValueError, TypeError) as exc:
            decision, reason, decided_by = "verify", f"Jev unavailable ({exc}): check it yourself", "fallback"
            entry["error"] = str(exc)
        if decision == "complete" and not checks:
            decision, reason = "verify", "looks done, but no checks were run: run the tests before calling it complete"
    result = {
        "decision": decision,
        "reason": reason,
        "decided_by": decided_by,
        "next_model": NEXT_MODEL.get(model, "") if decision == "escalate" else "",
        "evidence": {k: v for k, v in facts.items() if k != "changed_files"}
        | {"changed_files": len(files), "checks": [{k: c[k] for k in ("command", "exit", "seconds")} for c in checks]},
    }
    jevlib.log(FEATURE, entry | {"decision": decision, "decided_by": decided_by, "attempt": attempt, "model": model,
                                 "checks_failed": facts["checks_failed"], "changed_files": len(files)})
    return result


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--task", default="", help="what was asked, in a sentence or two")
    p.add_argument("--snapshot", metavar="NAME", help="record already-changed files before the task starts, then exit")
    p.add_argument("--since", metavar="NAME", default="", help="judge only files changed since --snapshot NAME")
    p.add_argument("--run", action="append", default=[], help="a check command (repeatable)")
    p.add_argument("--scope", action="append", default=[], help="glob of files the task may change (repeatable)")
    p.add_argument("--model", default="", choices=["", "haiku", "sonnet", "opus"], help="model that did this cycle")
    p.add_argument("--attempt", type=int, default=1)
    p.add_argument("--no-changes", action="store_true", help="the task is not expected to change files")
    p.add_argument("--notes", default="", help="short extra evidence, e.g. the worker's own report")
    p.add_argument("--base", default="HEAD", help="git ref to diff against (default: uncommitted changes)")
    p.add_argument("--timeout", type=int, default=600, help="seconds per check")
    p.add_argument("--no-diff", action="store_true", help="send only the diff summary, not the code")
    a = p.parse_args()
    if a.snapshot:
        print(json.dumps(take_snapshot(a.snapshot, a.base)))
        return 0
    if not a.task:
        p.error("--task is required")
    print(json.dumps(step(a.task, a.run, a.scope, a.model, a.attempt, not a.no_changes, a.notes, a.base, a.timeout,
                          not a.no_diff, a.since),
                     indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
