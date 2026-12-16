#!/usr/bin/env python3
"""jevq — let Jev make a quick decision so Claude doesn't have to read everything.

    jevq find  --goal "the Sign in button" < snapshot.yml       # the few lines that matter
    jevq check --question "Did the build succeed?" < build.log  # yes/no probability
    jevq pick  --question "Which file holds the retry logic?" --option a.py --option b.py
    jevq pick  --question "..." --option "fast=Skip the cache" --option "safe=Rebuild everything"

`find` cuts the input into numbered lines (blocks of 150 lines, asked in parallel) and asks a
Choice "which line is <goal>" plus a Noul "is <goal> here at all" per block, then prints the
best lines with their line numbers. Use it on playwright-cli snapshots, logs, test output,
long files: read the 3 lines it returns instead of the 3,000 it skipped. `exists` near 0
means the thing is not there; don't go looking for it.

Input is redacted (things that look like keys, tokens, emails) before it leaves the machine.
Needs TYPESAFE_API_KEY (environment, or the env file nova.toml's [jev] env_file names). Pattern: TypeSafe "Line-by-line
search" cookbook. Exit code 2 when Jev is unavailable, so a caller can fall back to reading.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import os
import stat
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import jevlib  # noqa: E402

FEATURE = "jevq"
BLOCK = 150          # lines per request
MAX_LINES = 3000     # 20 parallel requests at most
LINE_CHARS = 240     # long lines are cut (minified JS, base64 …)
D = jevlib.DATA_NOTE


def has_stdin() -> bool:
    """Whether something was piped in. An agent's shell hands its commands an open socket that never ends:
    reading it would hang until the agent's own time limit."""
    return not (sys.stdin.isatty() or stat.S_ISSOCK(os.fstat(sys.stdin.fileno()).st_mode))


def read_input(path: str | None) -> str:
    if path:
        return Path(path).read_text(errors="replace")
    if not has_stdin():
        raise SystemExit("jevq: nothing to read; give --file or pipe the text in.")
    return sys.stdin.read()


def _find_block(goal: str, lines: list[tuple[int, str]]) -> dict:
    ids = [f"L{n}" for n, _ in lines]
    document = "\n".join(f"L{n}: {jevlib.redact(text[:LINE_CHARS], LINE_CHARS + 40)}" for n, text in lines)
    questions = {
        "where": {"type": "choice",
                  "instructions": f"Which line in `document` is the best match for: {goal}?" + D,
                  "criteria": {i: None for i in ids}},
        "exists": {"type": "noul",
                   "instructions": f"Does `document` contain {goal}?" + D,
                   "criteria": {"true": "At least one line in `document` is or directly shows it.",
                                "false": "No line in `document` is or shows it; only related or similar things."}},
    }
    answers, usage = jevlib.ask({"document": document}, questions, timeout=15.0)
    return {"probs": answers["where"]["probabilities"], "exists": float(answers["exists"]["noul"]),
            "tokens": usage.get("input_tokens", 0)}


def find(goal: str, text: str, top: int, context: int) -> int:
    all_lines = text.splitlines()
    numbered = [(i + 1, line) for i, line in enumerate(all_lines) if line.strip()][:MAX_LINES]
    if not numbered:
        print("exists=0.00 (empty input)")
        return 0
    blocks = [numbered[i:i + BLOCK] for i in range(0, len(numbered), BLOCK)]
    t0 = time.monotonic()
    with cf.ThreadPoolExecutor(max_workers=min(8, len(blocks))) as pool:
        results = list(pool.map(lambda b: _find_block(goal, b), blocks))
    exists = max(r["exists"] for r in results)
    scored = []
    for r in results:
        for lid, p in r["probs"].items():
            scored.append((r["exists"] * float(p), int(lid[1:])))
    scored.sort(reverse=True)
    picked = [n for s, n in scored[:top] if s >= 0.02] or [scored[0][1]]
    tokens = sum(r["tokens"] for r in results)
    jevlib.log(FEATURE, {"cmd": "find", "called": True, "lines": len(numbered), "blocks": len(blocks),
                         "exists": round(exists, 3), "input_tokens": tokens,
                         "latency_ms": round((time.monotonic() - t0) * 1000)})
    verdict = "found" if exists >= 0.7 else ("probably not there" if exists < 0.3 else "unsure")
    print(f"exists={exists:.2f} ({verdict}); {len(numbered)} lines searched, best matches:")
    shown: set[int] = set()
    for n in sorted(picked, key=lambda n: -next(s for s, m in scored if m == n)):
        for k in range(max(1, n - context), min(len(all_lines), n + context) + 1):
            if k in shown:
                continue
            shown.add(k)
            mark = ">" if k == n else " "
            print(f"{mark}{k:>6}: {all_lines[k - 1][:400]}")
        if context:
            print("   ---")
    return 0


def check(question: str, text: str) -> int:
    state = {"content": jevlib.redact(jevlib.tail(text, 60000), 61000)}
    q = {"answer": {"type": "noul", "instructions": f"{question} Answer from `content` only." + D}}
    answers, usage = jevlib.ask(state, q, timeout=15.0)
    p = float(answers["answer"]["noul"])
    jevlib.log(FEATURE, {"cmd": "check", "called": True, "noul": p, "input_tokens": usage.get("input_tokens")})
    word = "yes" if p >= 0.7 else ("no" if p <= 0.3 else "unsure")
    print(f"{word} {p:.2f}")
    return 0


def pick(question: str, options: list[str], text: str) -> int:
    criteria = {}
    for opt in options:
        name, _, desc = opt.partition("=")
        criteria[name.strip()] = desc.strip() or None
    state = {"content": jevlib.redact(jevlib.tail(text, 60000), 61000)} if text.strip() else {"content": "(none)"}
    q = {"answer": {"type": "choice", "instructions": question + D, "criteria": criteria}}
    answers, usage = jevlib.ask(state, q, timeout=15.0)
    a = answers["answer"]
    jevlib.log(FEATURE, {"cmd": "pick", "called": True, "options": len(criteria),
                         "confidence": a.get("confidence"), "input_tokens": usage.get("input_tokens")})
    ranked = sorted(a["probabilities"].items(), key=lambda kv: -kv[1])
    print(f"{a['choice']} (confidence {float(a.get('confidence', 0)):.2f})")
    for name, p in ranked:
        print(f"  {p:.2f}  {name}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(prog="jevq", description=__doc__.splitlines()[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("find", help="the lines that match a goal")
    f.add_argument("--goal", required=True, help='what you are looking for, e.g. "the Sign in button"')
    f.add_argument("--file")
    f.add_argument("--top", type=int, default=3)
    f.add_argument("--context", type=int, default=0, help="lines of context around each match")
    c = sub.add_parser("check", help="yes/no question about the input")
    c.add_argument("--question", required=True)
    c.add_argument("--file")
    k = sub.add_parser("pick", help="choose one option (input optional)")
    k.add_argument("--question", required=True)
    k.add_argument("--option", action="append", required=True, help="name or name=description (repeat)")
    k.add_argument("--file")
    a = p.parse_args()
    try:
        if a.cmd == "find":
            return find(a.goal, read_input(a.file), a.top, a.context)
        if a.cmd == "check":
            return check(a.question, read_input(a.file))
        text = read_input(a.file) if (a.file or has_stdin()) else ""
        return pick(a.question, a.option, text)
    except jevlib.JevError as exc:
        print(f"jevq: Jev unavailable ({exc}); read the input yourself.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
