#!/usr/bin/env python3
"""Local (Ollama) memory pass — runs in place of Claude for `local/*` models (no LLM tool loop).

NOVA's runner routes runs whose model starts with `local/` here ([runs] local_agent). Output is Claude
Code stream-json (the same format `claude -p` emits) so NOVA shows progress like any other run.

Every scheduled run (default every 6h, see scheduler/config.yaml):
  1. Finds unconsolidated sessions: Claude Code transcripts (~/.claude/projects)
     and NOVA's finished runs.
  2. Asks a local Ollama model (single shot, JSON mode) for atomic facts, whether
     the session is substantive, and a short digest.
  3. Stores high-confidence, de-duplicated facts directly (tag `local-extract`).
  4. Marks trivial sessions `consolidated` with no Claude involvement.
  5. Queues ONE `memory-consolidate` review run on the default agent backend
     (opencode/deepseek; override with LOCAL_MEMORY_CONSOLIDATE_BACKEND) with the
     digests of sessions that need synthesis (user model, Obsidian promotion), if any.

Env: OLLAMA_URL (http://127.0.0.1:11434), LLAMACPP_URL (empty; when set, a llama.cpp server answers instead of Ollama),
LOCAL_MEMORY_MODEL (qwen3.5:9b),
LOCAL_MEMORY_MAX_SESSIONS (15), LOCAL_MEMORY_BUDGET_S (1500),
LOCAL_MEMORY_CONSOLIDATE_BACKEND (opencode), LOCAL_MEMORY_CONSOLIDATE_MODEL
(opencode/deepseek-v4.1-flash-free; haiku when the backend is claude), LOCAL_MEMORY_LOOKBACK_DAYS (14).
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nova_client  # noqa: E402
import nova_settings  # noqa: E402

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
LLAMACPP_URL = os.environ.get("LLAMACPP_URL", "").rstrip("/")
MODEL = os.environ.get("LOCAL_MEMORY_MODEL", "qwen3.5:9b")
MAX_SESSIONS = int(os.environ.get("LOCAL_MEMORY_MAX_SESSIONS", "15"))
BUDGET_S = int(os.environ.get("LOCAL_MEMORY_BUDGET_S", "1500"))
CONSOLIDATE_BACKEND = os.environ.get("LOCAL_MEMORY_CONSOLIDATE_BACKEND", "opencode")
CONSOLIDATE_MODEL = os.environ.get("LOCAL_MEMORY_CONSOLIDATE_MODEL") or (
    "haiku" if CONSOLIDATE_BACKEND == "claude"
    else os.environ.get("OPENCODE_MODEL", "opencode/deepseek-v4.1-flash-free"))
LOOKBACK_DAYS = int(os.environ.get("LOCAL_MEMORY_LOOKBACK_DAYS", "14"))
DRY_RUN = os.environ.get("LOCAL_MEMORY_DRY_RUN") == "1"  # extract + report, write nothing
CLAUDE_PROJECTS = Path(os.environ.get("CLAUDE_PROJECTS_DIR", "~/.claude/projects")).expanduser()
TEXT_BUDGET = 14000  # chars of conversation sent to the model (~4k tokens)
MIN_CONFIDENCE = 0.8
KINDS = {"preference", "environment", "tool", "error", "learning"}

INFRA_PATTERNS = (
    "memory-observe", "memory-consolidate", "memory-sync", "dream", "self-improvement-review",
    "skill-lifecycle", "skill-feedback", "backup", "health-check", "smoke", "test-auth",
    "you are a task decomposer", "meeting-prep", "scrum-update",
)

PROMPT = """You extract long-term memory about THE USER from an AI coding-agent session.
Return JSON only, with this shape:
{"substantive": bool, "needs_synthesis": bool, "digest": str,
 "facts": [{"content": str, "kind": "preference|environment|tool|error|learning", "domain": str, "confidence": number, "quote": str}]}

A fact must be about the user, their machines, or how their tools behave for them. Only extract:
- preference: something the USER explicitly asked for or corrected ("use uv, not pip").
- environment: a host, port, path or env var the user's setup really uses.
- tool: a quirk of a tool the user relies on, observed in this session.
- error: a recurring error and the fix that worked.
NEVER extract:
- content of documents, code, test data, personas, students, or tickets the agent read or wrote;
- default values found by reading source code; generic programming knowledge;
- what was done in this session, plans, temporary state, dates;
- anything the assistant guessed that the user did not confirm.
Write each fact as one standalone sentence. If unsure, leave it out: most sessions have 0-2 facts.
- domain: short project/component name (e.g. "nova", "python"), or "general".
- confidence: 0-1.
- quote: the exact words copied from the session that support the fact (at least 12 characters, no rewording).
- substantive: false for trivial Q&A, smoke tests, automated checks, or no real work.
- needs_synthesis: true only for design decisions, multi-step debugging with a lesson,
  or architecture knowledge worth a wiki page.
- digest: 2-4 sentences: what was worked on, decisions, errors and fixes. "" if not substantive.

SESSION:
"""


# ── stream-json output (Claude Code format) ────────────────────────────────────

_msg_n = 0


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _msg_id() -> str:
    global _msg_n
    _msg_n += 1
    return f"local_msg_{_msg_n}"


def say(text: str) -> None:
    emit({"type": "assistant", "message": {"id": _msg_id(), "role": "assistant",
                                            "content": [{"type": "text", "text": text}]}})


def tool(name: str, args: dict, result: str) -> None:
    tid = f"local_tool_{_msg_n + 1}"
    emit({"type": "assistant", "message": {"id": _msg_id(), "role": "assistant",
                                            "content": [{"type": "tool_use", "id": tid, "name": name, "input": args}]}})
    emit({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": tid, "content": result[:500], "is_error": False}]}})


def finish(ok: bool, session_id: str, message: str = "") -> None:
    emit({"type": "result", "subtype": "success" if ok else "error_during_execution", "is_error": not ok,
          "result": message, "session_id": session_id, "total_cost_usd": 0.0, "num_turns": 1})


# ── discovery ──────────────────────────────────────────────────────────────────

def db() -> sqlite3.Connection:
    """Read-only: NOVA's memory.db, with NOVA's nova.db attached for its runs."""
    con = sqlite3.connect(f"file:{nova_settings.memory_db()}?mode=ro", uri=True, timeout=10)
    con.execute("ATTACH DATABASE ? AS nova", (f"file:{nova_settings.nova_db()}?mode=ro",))
    return con


def consolidated_session_ids(con: sqlite3.Connection) -> set[str]:
    rows = con.execute(
        """SELECT DISTINCT ms.cursor_session_id FROM memory_conclusions mc
           JOIN memory_sessions ms ON mc.session_id = ms.id
           WHERE EXISTS (SELECT 1 FROM json_each(mc.tags) WHERE value = 'consolidated')""").fetchall()
    return {r[0] for r in rows if r[0]}


def runner_session_ids(con: sqlite3.Connection) -> set[str]:
    """Sessions of NOVA's own runs — consolidated via their run output instead."""
    return {r[0] for r in con.execute("SELECT session_id FROM nova.runs WHERE session_id IS NOT NULL")}


def find_transcripts() -> list[tuple[str, Path, str]]:
    cutoff = time.time() - LOOKBACK_DAYS * 86400
    found: list[tuple[str, Path, str]] = []
    if CLAUDE_PROJECTS.is_dir():
        for f in CLAUDE_PROJECTS.glob("*/*.jsonl"):
            found.append((f.stem, f, "claude"))
    # Skip transcripts still being written (touched in the last 20 min) and very old ones.
    now = time.time()
    found = [t for t in found if cutoff < t[1].stat().st_mtime < now - 1200]
    return sorted(found, key=lambda t: t[1].stat().st_mtime)


def unconsolidated_runs(con: sqlite3.Connection, limit: int) -> list[tuple[str, str, str]]:
    rows = con.execute(
        """SELECT r.id, COALESCE(r.skill,''), r.output FROM nova.runs r
           WHERE r.status='finished' AND LENGTH(r.output) > 200
             AND COALESCE(r.prompt,'') NOT LIKE '%Run scheduled routine:%'
             AND r.parent_run_id IS NULL
             AND r.finished_at > strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?)
             AND r.id NOT IN (SELECT substr(content, 19) FROM memory_conclusions
                              WHERE content LIKE 'Run consolidated: %')
           ORDER BY r.finished_at ASC LIMIT 50""", (f"-{LOOKBACK_DAYS} days",)).fetchall()
    out = []
    for rid, name, output in rows:
        if any(p in name.lower() for p in INFRA_PATTERNS) or name.lower().startswith("run scheduled"):
            continue
        out.append((rid, name, output))
        if len(out) >= limit:
            break
    return out


def transcript_text(path: Path) -> str:
    """User + assistant prose only (no tool payloads), newest content kept within budget."""
    lines: list[str] = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            role = obj.get("type") if obj.get("type") in ("user", "assistant") else obj.get("role")
            if role not in ("user", "assistant"):
                continue
            msg = obj.get("message") or {}
            content = msg.get("content", obj.get("content", ""))
            if isinstance(content, list):
                content = " ".join(c.get("text", "") for c in content
                                   if isinstance(c, dict) and c.get("type") == "text")
            if isinstance(content, str) and content.strip():
                lines.append(f"{role.upper()}: {content.strip()[:3000]}")
    text = "\n".join(lines)
    return text[-TEXT_BUDGET:]


# ── model + memory ─────────────────────────────────────────────────────────────

VERIFY_PROMPT = """Now audit your candidate facts:
{facts}

Keep a fact ONLY if all three are true:
1. It is about the human user or their own machines, accounts and tools. Not about a student,
   persona, test subject, customer, course content, document, or code the agent was reading.
2. A USER message in the session states or confirms it.
3. It will still be true in 6 months.
Return JSON only: {{"keep": [indices of facts to keep]}}"""


# The AMD iGPU (ROCm) runner crashes intermittently. After the first crash in a pass,
# requests fall back to CPU-only (num_gpu=0) — ~3x slower but reliable.
_cpu_mode = False
CPU_TEXT_BUDGET = 7000


def _generate_llamacpp(prompt: str, context: list | None) -> tuple[dict, list]:
    """One turn on the llama.cpp server; the returned messages continue the conversation (its prompt cache keeps that cheap)."""
    messages = (context or []) + [{"role": "user", "content": prompt}]
    body = {"model": MODEL, "messages": messages, "temperature": 0.1,
            "response_format": {"type": "json_object"}, "chat_template_kwargs": {"enable_thinking": False}}
    req = urllib.request.Request(f"{LLAMACPP_URL}/v1/chat/completions", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=900) as resp:
                reply = json.load(resp)["choices"][0]["message"]
            break
        except (KeyError, IndexError, TypeError):  # a 200 without a message: an empty answer
            return {}, messages
        except urllib.error.HTTPError as exc:
            if exc.code < 500 or attempt == 2:
                raise
            time.sleep(5)
    try:
        content = reply.get("content") or ""
        data = json.loads(content or "{}")
    except json.JSONDecodeError:
        data = {}
    return (data if isinstance(data, dict) else {}), messages + [{"role": "assistant", "content": content}]


def _generate(prompt: str, context: list | None = None) -> tuple[dict, list | None]:
    global _cpu_mode
    if LLAMACPP_URL:
        return _generate_llamacpp(prompt, context)
    options: dict = {"num_ctx": 8192, "temperature": 0.1}
    if _cpu_mode:
        options["num_gpu"] = 0
    body: dict = {"model": MODEL, "prompt": prompt, "stream": False, "format": "json",
                  "think": False, "keep_alive": "5m", "options": options}
    if context:
        body["context"] = context  # continue from the already-processed transcript (no re-prefill)
    req = urllib.request.Request(f"{OLLAMA_URL}/api/generate", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    # The ROCm iGPU runner occasionally crashes (HTTP 500 "post predict: EOF");
    # Ollama restarts it on the next request, so retry with a short pause.
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=900) as resp:
                payload = json.load(resp)
            break
        except urllib.error.HTTPError as exc:
            if exc.code < 500 or attempt == 2:
                raise
            if not _cpu_mode:
                _cpu_mode = True
                say("\n_GPU runner crashed — continuing on CPU (slower)._\n")
                body["options"]["num_gpu"] = 0
                req = urllib.request.Request(f"{OLLAMA_URL}/api/generate", json.dumps(body).encode(),
                                             {"Content-Type": "application/json"})
            time.sleep(5)
    try:
        data = json.loads(payload.get("response") or "{}")
    except json.JSONDecodeError:
        data = {}
    return (data if isinstance(data, dict) else {}), payload.get("context")


def ollama_extract(text: str) -> dict:
    """Extract, then self-verify candidate facts against the same session context."""
    data, context = _generate(PROMPT + text)
    facts = data.get("facts") if isinstance(data.get("facts"), list) else []
    if facts and context:
        listing = "\n".join(f"{i}. {f.get('content')}" for i, f in enumerate(facts) if isinstance(f, dict))
        verdict, _ = _generate(VERIFY_PROMPT.format(facts=listing), context)
        keep = {int(i) for i in verdict.get("keep", []) if str(i).lstrip("-").isdigit()}
        data["facts"] = [f for i, f in enumerate(facts) if i in keep]
        data["rejected"] = len(facts) - len(data["facts"])
    return data


_EPHEMERAL = re.compile(
    r"\b(20\d\d|today|yesterday|this session|currently|will be|was (refreshed|updated|run)|"
    r"just|in this (task|conversation))\b", re.I)
_WORD = re.compile(r"[a-z0-9_./-]{3,}")


def _tokens(s: str) -> set[str]:
    return set(_WORD.findall(s.lower()))


def is_duplicate(content: str) -> bool:
    words = sorted(_tokens(content), key=len, reverse=True)[:5]
    if not words:
        return True
    try:
        results = nova_client.memory_search(" ".join(words), limit=5)
    except Exception:
        return False
    mine = _tokens(content)
    for r in results:
        theirs = _tokens(str(r.get("content", "")))
        if mine and theirs and len(mine & theirs) / len(mine | theirs) >= 0.6:
            return True
    return False


def _squash(s: str) -> str:
    return " ".join(s.split()).casefold()


def clean_facts(raw: object, text: str) -> tuple[list[dict], int]:
    """The usable facts, and how many were dropped because their quote is not in `text` (the transcript)."""
    facts, dropped, squashed = [], 0, _squash(text)
    for f in raw if isinstance(raw, list) else []:
        if not isinstance(f, dict):
            continue
        content = str(f.get("content") or "").strip()
        kind = str(f.get("kind") or "").strip().lower()
        try:
            conf = float(f.get("confidence", 0))
        except (TypeError, ValueError):
            conf = 0.0
        if (len(content) < 15 or len(content) > 400 or kind not in KINDS
                or conf < MIN_CONFIDENCE or _EPHEMERAL.search(content)):
            continue
        quote = f.get("quote")
        if not isinstance(quote, str) or len(quote.strip()) < 12 or _squash(quote) not in squashed:
            dropped += 1
            continue
        domain = re.sub(r"[^a-z0-9._-]+", "-", str(f.get("domain") or "general").lower()).strip("-")
        facts.append({"content": content, "kind": kind, "domain": domain or "general"})
    return facts, dropped


def memory_usage() -> tuple[int, int] | None:
    """(chars used by real facts, MEMORY_BUDGET_CHARS) — the same rule as NOVA's memstore."""
    budget = int(os.environ.get("MEMORY_BUDGET_CHARS") or 200000)
    try:
        with db() as con:
            used = con.execute(
                """SELECT COALESCE(SUM(LENGTH(content)), 0) FROM memory_conclusions mc
                   WHERE NOT EXISTS (SELECT 1 FROM json_each(mc.tags)
                                     WHERE value IN ('consolidated', 'user_model'))""").fetchone()[0]
    except sqlite3.Error:
        return None
    return int(used), budget


class MemoryFull(Exception):
    """NOVA's memory budget is exhausted; nothing more can be stored."""


def store_facts(facts: list[dict], session_id: str) -> list[dict]:
    """Store de-duplicated facts; returns [{id, content, kind}] for the Claude review list."""
    stored: list[dict] = []
    try:
        import jev_memory  # Jev write gate (JEV_MEMORY): lasting? already stored? replaces an older fact?

        verdicts = jev_memory.gate(facts, session_id)
    except Exception:
        verdicts = None
    for idx, f in enumerate(facts):
        verdict = verdicts[idx] if verdicts else None
        if verdict and verdict["mode"] == "on" and not verdict["keep"]:
            say(f"  - Jev gate skipped ({'duplicate' if verdict['duplicate'] else 'not lasting'}): {f['content'][:80]}\n")
            continue
        if is_duplicate(f["content"]):
            continue
        if DRY_RUN:
            say(f"  - (dry run) would store [{f['kind']}/{f['domain']}] {f['content']}\n")
            stored.append({"id": "dry-run", **f})
            continue
        try:
            fid = nova_client.memory_store(f["content"], [f["kind"], f["domain"], "local-extract"], session_id)
        except nova_client.NovaError as exc:
            usage = memory_usage()
            if "exceed limit" in str(exc) or (usage and usage[0] + len(f["content"]) > usage[1]):
                detail = f"{usage[0]:,}/{usage[1]:,} chars used" if usage else str(exc)
                raise MemoryFull(detail) from exc
            raise
        # Jev thinks the new fact makes these older ones outdated: the Claude review run checks
        # and updates them (never deleted automatically — an old fact often holds more than one thing).
        outdated = verdict["outdated"] if verdict and verdict["mode"] == "on" else []
        stored.append({"id": fid, **f, **({"may_outdate": outdated} if outdated else {})})
    return stored


def mark_session(session_id: str, note: str) -> None:
    if DRY_RUN:
        return
    nova_client.memory_store(note, ["consolidated", "local-extract"], session_id)


def mark_run(run_id: str) -> None:
    if DRY_RUN:
        return
    nova_client.memory_store(f"Run consolidated: {run_id}", ["consolidated", "local-extract"], run_id)


def queue_review(items: list[dict], facts: list[dict]) -> str | None:
    """One small Claude run: review the local facts, and synthesize digests if any."""
    parts = ["## Local pre-pass digest\n\nThe local memory pass (Ollama) already ran. "
             "Follow the memory-consolidate skill's **Digest mode**."]
    if facts:
        parts.append("### Facts stored by the local model (review these)\n" + "\n".join(
            f"- `{f['id']}` [{f['kind']}/{f['domain']}] {f['content']}"
            + (f" — Jev: may make these older facts outdated: {', '.join(f'`{o}`' for o in f['may_outdate'])}. "
               "Check each; if part of it is no longer true, store a corrected version and memory_delete the old one."
               if f.get("may_outdate") else "")
            for f in facts))
    for it in items:
        parts.append(f"### Needs synthesis: {it['kind']} `{it['id']}` ({it['label']})\n{it['digest']}")
    prompt = "\n\n".join(parts)
    # "auto", not "opencode": an explicit opencode choice disables the runner's Claude fallback,
    # and a free-model failure would then leave the consolidation undone.
    backend = "auto" if CONSOLIDATE_BACKEND == "opencode" else CONSOLIDATE_BACKEND
    body = json.dumps({"skillNames": ["memory-consolidate"], "runName": "memory-consolidate",
                       "input": prompt, "model": CONSOLIDATE_MODEL, "agent_backend": backend,
                       "auto_finish": True}).encode()
    return nova_client.trigger(json.loads(body))


# ── main ───────────────────────────────────────────────────────────────────────

def run() -> int:
    started = time.time()
    session_id = f"local-memory-{int(started)}"
    emit({"type": "system", "subtype": "init", "session_id": session_id})
    say(f"Local memory pass with `{MODEL}` (budget {BUDGET_S // 60} min, max {MAX_SESSIONS} sources).\n\n")

    try:
        with db() as con:
            done = consolidated_session_ids(con)
            runner_sids = runner_session_ids(con)
            runs = unconsolidated_runs(con, MAX_SESSIONS)
    except sqlite3.Error as exc:
        finish(False, session_id, f"cannot read NOVA's databases: {exc}")
        return 1

    work: list[dict] = []
    for sid, path, origin in find_transcripts():
        if sid in done:
            continue
        if sid in runner_sids:
            continue  # NOVA's runs: consolidated via run output below
        work.append({"kind": "session", "id": sid, "label": f"{origin}:{path.parent.name}", "path": path})
    for rid, name, output in runs:
        label = (name.strip().splitlines() or ["run"])[0][:60]
        work.append({"kind": "run", "id": rid, "label": label, "text": output[-TEXT_BUDGET:]})
    total = len(work)
    work = work[:MAX_SESSIONS]
    say(f"Found {total} unconsolidated source(s); processing {len(work)}.\n\n")

    stored_total = trivial = dropped_total = 0
    failures_in_row = 0
    skipped = 0
    memory_full: str | None = None
    to_synthesize: list[dict] = []
    all_new_facts: list[dict] = []
    for item in work:
        if time.time() - started > BUDGET_S:
            say("\nTime budget reached — the rest waits for the next pass.\n")
            break
        text = item.get("text") or transcript_text(item["path"])
        if _cpu_mode:
            text = text[-CPU_TEXT_BUDGET:]
        worth = None
        if len(text) >= 200:
            try:
                import jev_memory  # Jev triage (~0.3 s) before the slow local model (JEV_MEMORY)

                worth = jev_memory.session_worth(text, item["id"])
            except Exception:
                worth = None
        if len(text) < 200 or (worth is not None and worth < jev_memory.SKIP_BELOW):
            if worth is not None:
                say(f"- `{item['id'][:8]}` {item['label']}: Jev says nothing to remember ({worth:.2f}), "
                    "skipped Ollama\n")
            result = {"substantive": False}
        else:
            t0 = time.time()
            try:
                result = ollama_extract(text)
            except Exception as exc:  # leave this source unmarked; the next pass retries it
                failures_in_row += 1
                skipped += 1
                say(f"- `{item['id'][:8]}` {item['label']}: Ollama failed ({exc}), will retry next pass\n")
                if failures_in_row >= 2:
                    say("\nOllama failed twice in a row — stopping this pass.\n")
                    break
                continue
            failures_in_row = 0
            tool("Ollama", {"source": item["label"], "id": item["id"]},
                 f"{time.time() - t0:.0f}s, {len(result.get('facts') or [])} kept, "
                 f"{result.get('rejected', 0)} rejected by self-check")
        facts, dropped = clean_facts(result.get("facts"), text)
        dropped_total += dropped
        try:
            new_facts = store_facts(facts, item["id"]) if facts else []
        except MemoryFull as exc:
            # Leave this source unmarked so a later pass retries it once there is room.
            memory_full = str(exc)
            say(f"\n**Memory is full** — {exc}\nRaise MEMORY_BUDGET_CHARS or prune memory; "
                "unprocessed sessions stay queued for the next pass.\n")
            break
        stored = len(new_facts)
        stored_total += stored
        all_new_facts.extend(new_facts)
        digest = str(result.get("digest") or "").strip()
        if result.get("substantive") and result.get("needs_synthesis") and digest:
            to_synthesize.append({**item, "digest": digest})
            say(f"- `{item['id'][:8]}` {item['label']}: {stored} fact(s) stored, **queued for synthesis**\n")
            continue  # Claude writes the consolidated marker in digest mode
        if not result.get("substantive"):
            trivial += 1
        if item["kind"] == "run":
            mark_run(item["id"])
        else:
            mark_session(item["id"], f"Session consolidated locally ({stored} facts)")
        say(f"- `{item['id'][:8]}` {item['label']}: {stored} fact(s) stored\n")

    queued = None
    needs_claude = bool(to_synthesize or all_new_facts)
    if needs_claude and DRY_RUN:
        say(f"\n(dry run) would queue one memory review: {len(all_new_facts)} fact(s), "
            f"{len(to_synthesize)} synthesis item(s)\n")
    elif needs_claude:
        queued = queue_review(to_synthesize, all_new_facts)
    summary = (f"\n**Done in {time.time() - started:.0f}s.** {stored_total} fact(s) stored, "
               f"{trivial} trivial source(s) closed, "
               + (f"{skipped} skipped after Ollama errors, " if skipped else "")
               + (f"{dropped_total} dropped (no quote in the transcript), " if dropped_total else "")
               + (f"one memory review queued ({CONSOLIDATE_BACKEND}): {len(all_new_facts)} fact(s) to check, "
                  f"{len(to_synthesize)} to synthesize." if queued else "no memory review run needed."))
    say(summary + "\n")
    if memory_full:
        finish(False, session_id, f"memory full: {memory_full}")
        return 1
    finish(True, session_id)
    return 0


def main(argv: list[str]) -> int:
    if argv and argv[0] == "status":
        print("Authenticated (local Ollama)")
        return 0
    if argv and argv[0] in ("--list-models", "list-models"):
        print(f"local/ollama - Local Ollama memory pass ({MODEL})")
        return 0
    if not sys.stdin.isatty():
        sys.stdin.read()  # prompt is unused; drain it
    return run()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
