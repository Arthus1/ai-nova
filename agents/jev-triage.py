#!/usr/bin/env python3
"""Jev triages code/security review findings: fix now, accept as a risk, or reject as not real.

    python3 agents/jev-triage.py --task "what the change does" --file findings.txt
    printf '%s\n' "src/a.ts:42 — high: X is not escaped" "..." | python3 agents/jev-triage.py --task "..."

One finding per line (or blank-line separated). When a finding names `path:line`, the code around
that line (±15 lines, from the current working tree) is sent with it, so Jev judges the claim
against the code rather than the reviewer's wording. All findings go in one request.

Prints JSON: one {finding, verdict, real, confidence} per finding. verdict is fix_now, accept_risk,
reject, or decide_yourself (Jev unsure or unavailable). Decisions logged to <data>/jev/triage.jsonl
(numbers only).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import jevlib  # noqa: E402

FEATURE = "triage"
D = jevlib.DATA_NOTE
LOC = re.compile(r"([\w./@-]+\.[A-Za-z]{1,5}):(\d+)")
CONTEXT = 15


def split_findings(text: str) -> list[str]:
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    if len(blocks) == 1:  # one per line
        blocks = [ln.strip(" -*\t") for ln in text.splitlines() if ln.strip(" -*\t")]
    return blocks


def code_for(finding: str, root: Path) -> str:
    m = LOC.search(finding)
    if not m:
        return "(no file:line given)"
    path = (root / m.group(1)).resolve()
    if root.resolve() not in path.parents or not path.is_file():
        return "(file not found)"
    lines = path.read_text(errors="replace").splitlines()
    n = int(m.group(2))
    lo, hi = max(1, n - CONTEXT), min(len(lines), n + CONTEXT)
    return "\n".join(f"{i}: {lines[i - 1][:200]}" for i in range(lo, hi + 1))


def questions(n: int) -> dict:
    q = {}
    for i in range(n):
        q[f"real::{i}"] = {
            "type": "noul",
            "instructions": f"Does the code in `findings.F{i}.code` actually have the problem described in "
                            f"`findings.F{i}.claim`?" + D,
            "criteria": {"true": "The code shown has the problem as described.",
                         "false": "The code shown does not have it, it is already handled, or the claim misreads it."},
        }
        q[f"verdict::{i}"] = {
            "type": "choice",
            "instructions": f"For the change described in `task`, what should happen with `findings.F{i}`?" + D,
            "criteria": {
                "fix_now": "A real problem that could cause wrong results, data loss, a security hole or a crash in "
                           "normal use; worth fixing before shipping this change.",
                "accept_risk": "Real but minor, unlikely, or outside this change's scope: note it and move on.",
                "reject": "Not a real problem, already handled, or only a matter of taste.",
            },
        }
    return q


def decide(real: float, choice: str, conf: float) -> str:
    if real < 0.3 or (choice == "reject" and conf >= 0.7):  # not real, or clearly just taste
        return "reject"
    if conf < 0.6 or 0.3 <= real < 0.6:
        return "decide_yourself"
    return choice


def triage(task: str, findings: list[str], root: Path) -> list[dict]:
    if not findings:
        return []
    state = {"task": jevlib.redact(task, 1500) or "(unknown)",
             "findings": {f"F{i}": {"claim": jevlib.redact(f, 800), "code": jevlib.redact(code_for(f, root), 4000)}
                          for i, f in enumerate(findings)}}
    t0 = time.monotonic()
    entry: dict = {"called": True, "findings": len(findings)}
    try:
        a, usage = jevlib.ask(state, questions(len(findings)), timeout=15.0)
        out = []
        for i, f in enumerate(findings):
            real = jevlib.noul(a, f"real::{i}")
            choice, conf = jevlib.choice(a, f"verdict::{i}")
            out.append({"finding": f[:160], "verdict": decide(real, choice, conf), "real": round(real, 2),
                        "jev_choice": choice, "confidence": round(conf, 2)})
        entry.update({"verdicts": [o["verdict"] for o in out], "input_tokens": usage.get("input_tokens"),
                      "latency_ms": round((time.monotonic() - t0) * 1000)})
    except (jevlib.JevError, KeyError, ValueError, TypeError) as exc:
        entry["error"] = str(exc) or type(exc).__name__
        out = [{"finding": f[:160], "verdict": "decide_yourself", "error": entry["error"]} for f in findings]
    jevlib.log(FEATURE, entry)
    return out


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("--task", required=True, help="what the reviewed change does, 1-3 sentences")
    p.add_argument("--file", help="findings file (default: stdin)")
    p.add_argument("--root", default=".", help="repo root for resolving path:line (default: current folder)")
    a = p.parse_args()
    text = Path(a.file).read_text() if a.file else sys.stdin.read()
    print(json.dumps(triage(a.task, split_findings(text), Path(a.root)), indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
