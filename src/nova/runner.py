"""`nova runner`: claims queued runs from nova.db and runs the agent CLIs.

A separate process from the web core, so restarting the core never stops an agent.
Port of agent-runner.sh: backends, one fallback, the opencode stall watchdog, stop,
timeout, drain on restart.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

import httpx

from . import jev as jevmod
from . import loopguard, projects, reviewq, runs, schedules, uploads
from .agentstream import StreamParser, Summary
from .backends import (RunRefused, agent_command, auth_error, build_prompt, declared_window, listed_model, model_for,
                       pick_backend, resume_id, usage_limit)
from .config import Config
from .store import open_db

NO_COMPACT = "There is no Claude session to compact."
RESTART_ERROR = "Stopped by a runner restart. Resume continues in the same session."
STALL_HINTS = {"opencode": "free model unavailable?", "ollama": "local model too slow or stuck?"}
DRAIN_SECONDS = 600
STREAM_LIMIT = 8 * 1024 * 1024
OUTPUT_FLUSH_S = 0.5
INFO_EVERY_S = 60
MODELS_EVERY_S = 600
ANSWER_TAIL_CHARS = 600
CHORES_EVERY_S = 30  # schedules and the review queue are looked at twice a minute
SWEEP_EVERY_S = 3600
ERR_CHECK_S = 0.5  # how often a running opencode's stderr is looked at
ERR_TAIL_CHARS = 4000
ASK_RULE = ("Nobody is watching this run live, and it has no question tool. If a decision is hard to undo, or changes "
            "what gets done, stop and ask it at the end of your final message: the owner's reply continues this "
            "conversation. For anything else, choose and state your assumption.")
OPENCODE_LIMIT = "opencode's free usage limit is reached."  # attached files no run needs any more


class RunnerBusy(RuntimeError):
    """Another runner holds the lock."""


def is_compact(run: runs.Run) -> bool:
    return run.prompt.strip() == runs.COMPACT_PROMPT and not run.skill


@dataclass
class Attempt:
    status: str  # finished | error | cancelled
    error: str | None
    summary: Summary
    stderr: str = ""
    stalled: bool = False
    timed_out: bool = False


def empty_summary() -> Summary:
    return Summary(None, "", None, 0, 0, 0, 0, None, None)


def human_duration(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        minutes, rest = divmod(seconds, 60)
        return f"{minutes} min {rest} s" if rest else f"{minutes} min"
    hours, rest = divmod(seconds, 3600)
    return f"{hours} h {rest // 60} min" if rest // 60 else f"{hours} h"


def _parse_time(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def desktop_notify(title: str, body: str) -> None:
    """A desktop notification; silently nothing where notify-send is missing."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.Popen(["notify-send", "--app-name=NOVA", title, body],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


_REAL_JEV = object()


def _kill_group(pid: int | None, sig: int) -> None:
    if not pid:
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, sig)


def record_receipt(db, run: runs.Run) -> None:
    """Tell the conversation a chat-started run ended, with its id as the receipt."""
    if not run.conversation_id:
        return
    if db.execute("SELECT 1 FROM conversations WHERE id = ?", (run.conversation_id,)).fetchone() is None:
        return
    if run.status == "finished":
        start, end = _parse_time(run.started_at), _parse_time(run.finished_at)
        took = human_duration((end - start).total_seconds()) if start and end else "an unknown time"
        tail = run.output.strip().split("\n\n")[-1].strip()[-ANSWER_TAIL_CHARS:]
        answer, status = f"Run {run.id} finished in {took}." + (f"\n\n{tail}" if tail else ""), "ok"
    elif run.status == "cancelled":
        answer, status = f"Run {run.id} was stopped.", "cancelled"
    else:
        answer, status = f"Run {run.id} failed: {run.error}", "error"
    now = runs.now_iso()
    db.execute(
        "INSERT INTO turns(conversation_id, route, question, answer, sources, timings, model, status, "
        "created_at) VALUES (?, 'run', ?, ?, '[]', ?, ?, ?, ?)",
        (run.conversation_id, run.prompt, answer, json.dumps({"run_id": run.id}), run.model, status, now),
    )
    db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, run.conversation_id))
    db.commit()


def finish_run(db, run_id: str, **fields) -> runs.Run:
    runs.update_run(db, run_id, finished_at=runs.now_iso(), **fields)
    run = runs.get_run(db, run_id)
    record_receipt(db, run)  # type: ignore[arg-type]
    return run  # type: ignore[return-value]


def sweep_orphans(db) -> int:
    """At start-up: runs left running by a runner that is gone. Their agents are stopped too."""
    rows = db.execute("SELECT id, status, agent_pid FROM runs WHERE status IN ('running', 'cancelling')").fetchall()
    for row in rows:
        if runs.pid_alive(row["agent_pid"]):
            _kill_group(row["agent_pid"], signal.SIGKILL)
        if row["status"] == "cancelling":
            finish_run(db, row["id"], status="cancelled")
        else:
            finish_run(db, row["id"], status="error", error=RESTART_ERROR)
    return len(rows)


class Runner:
    def __init__(self, cfg: Config, *, poll_s: float = 1.0, stall_s: dict | None = None,
                 kill_grace_s: float = 10.0, timeout_s: float | None = None, max_s: float | None = None,
                 drain_s: float = DRAIN_SECONDS, list_models: bool = True,
                 chores_every_s: float = CHORES_EVERY_S, jev=_REAL_JEV, notify=None):
        self.cfg = cfg
        if jev is _REAL_JEV:  # tests pass None or a fake: the real one finds the owner's key
            from .net import Outbound
            jev = jevmod.Jev(cfg, Outbound())
        self.jev = jev
        self.notify = notify or desktop_notify
        self._watch_at: dict[str, float] = {}
        self._watching: set[str] = set()
        self._guards: dict[str, tuple[loopguard.Guard, int]] = {}  # run id -> guard, last event seq
        self.poll_s = poll_s
        self.stall_s = stall_s or {"opencode": 90.0, "ollama": 600.0}
        self.kill_grace_s = kill_grace_s
        self.timeout_s = timeout_s if timeout_s is not None else cfg.runs_timeout_minutes * 60
        self.max_s = max_s if max_s is not None else max(cfg.runs_max_minutes * 60, self.timeout_s)
        self.drain_s = drain_s
        self.list_models = list_models
        self.db = open_db(cfg.db_path)
        self.active: dict[str, asyncio.Task] = {}
        self.procs: dict[str, asyncio.subprocess.Process] = {}
        self.kill_reason: dict[str, str] = {}
        self.stopping = 0
        self._info: dict = {}
        self._ollama_up: bool | None = None  # Ollama itself, not the llama.cpp server; None until the first probe
        self._info_at = 0.0
        self._models: list[str] = []
        self._models_at = 0.0
        self._timers: set[asyncio.Task] = set()
        self.chores_every_s = chores_every_s
        self._chores_at: float | None = None
        self._swept_at: float | None = None
        self._seeded = False
        self._warned: set[str] = set()

    # -- lifecycle ------------------------------------------------------------

    def request_stop(self) -> None:
        """First call: finish the running agents (drain), claim nothing new. Second: stop them now."""
        self.stopping += 1
        if self.stopping >= 2:
            for run_id in list(self.procs):
                self._kill(run_id, "restart")

    async def run_forever(self) -> None:
        self.cfg.data_dir.mkdir(parents=True, exist_ok=True)
        lock_path = self.cfg.data_dir / "runner.lock"
        lock = open(lock_path, "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            raise RunnerBusy(f"Another NOVA runner is already running (lock {lock_path}).") from None
        try:
            sweep_orphans(self.db)
            drain_deadline: float | None = None
            while True:
                await self.tick()
                if self.stopping:
                    if not self.active:
                        break
                    drain_deadline = drain_deadline or time.monotonic() + self.drain_s
                    if time.monotonic() > drain_deadline:
                        self.request_stop()
                await asyncio.sleep(self.poll_s)
        finally:
            self.db.execute("DELETE FROM runner_heartbeat")
            self.db.commit()
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()

    async def tick(self) -> None:
        await self._heartbeat()
        self._chores()
        for row in self.db.execute("SELECT id FROM runs WHERE status = 'cancelling'").fetchall():
            if row["id"] in self.procs:
                self._kill(row["id"], "cancel")
            elif row["id"] not in self.active:
                finish_run(self.db, row["id"], status="cancelled")
        while not self.stopping and len(self.active) < self.cfg.runs_max_parallel:
            run = runs.claim_next(self.db, os.getpid())
            if run is None:
                break
            task = asyncio.create_task(self.execute(run))
            self.active[run.id] = task
            task.add_done_callback(lambda _t, run_id=run.id: self._done(run_id))
        self._loop_guard()
        self._supervise()

    def _done(self, run_id: str) -> None:
        self.active.pop(run_id, None)
        self._watch_at.pop(run_id, None)
        _guard, seq = self._guards.pop(run_id, None) or (None, 0)
        self._gate_blocks(run_id, runs.events_after(self.db, run_id, seq))  # a block in the run's last seconds

    # -- Jev ------------------------------------------------------------------

    async def _lane(self, run: runs.Run) -> tuple[runs.Run, str | None]:
        """Where Jev says this run should start: (the run to start, the Claude model a fallback uses)."""
        if self.jev is None or self.cfg.runs_pin:  # a pinned machine has one place to start
            return run, None
        try:
            decision = await self.jev.lane(run)
        except Exception:  # noqa: BLE001 - Jev never stops a run
            return run, None
        if decision is None:
            return run, None
        said = f"Jev: {jevmod.WORDS.get(decision.lane, decision.lane)} ({decision.confidence:.2f})"
        result, fallback = run, None
        if decision.start_model:
            until = jevmod.claude_limited(self.cfg)
            if until:
                text = (f"{said} would start on Claude {decision.start_model}, but Claude is at its usage limit "
                        f"until {datetime.fromtimestamp(until):%H:%M}, so it started on free opencode.")
            elif not shutil.which(self.cfg.claude_bin):
                text = f"{said} would start on Claude {decision.start_model}, but Claude Code is not installed."
            else:
                text = f"{said}, so it started on Claude {decision.start_model}."
                result = replace(run, model_choice=decision.start_model)  # this attempt only, not stored
        elif decision.fallback_model:
            text = f"{said}: free opencode first; if it falls back to Claude, {decision.fallback_model}."
            fallback = decision.fallback_model
        else:
            text = f"{said}, free opencode as usual."
        runs.append_event(self.db, run.id, "note", {"text": text, "jev": decision.lane})
        return result, fallback

    def _loop_guard(self) -> None:
        """Alert (once per kind) when a running agent repeats a failing or polling call; never acts on the run."""
        self._guards = {run_id: g for run_id, g in self._guards.items() if run_id in self.active}
        for run_id in list(self.active):
            guard, seq = self._guards.get(run_id) or (loopguard.Guard(self.cfg.runs_loop_repeat), 0)
            if not seq:  # first look, maybe after a restart: what was already alerted stays quiet
                guard.hit = {a["kind"] for a in runs.alerts(self.db, [run_id]).get(run_id, [])}
            events = runs.events_after(self.db, run_id, seq)
            if events:
                seq = events[-1]["seq"]
            self._guards[run_id] = (guard, seq)
            self._gate_blocks(run_id, events)
            for kind in guard.feed(events):
                what = (f"made the same failing call {guard.repeat} times in a row" if kind == "loop_fail"
                        else "keeps repeating the same call with only waits in between")
                tool = re.sub(r"[^\w.:-]", "", guard.tool[kind])[:60]  # the agent names it: keep markup out of the notification
                text = f"Loop guard: this run {what} (`{tool}`)."
                runs.append_event(self.db, run_id, "note", {"text": text, "jev": kind, "alert": True})
                self.notify("A NOVA run needs a look", f"Run {run_id}: {text} Open Runs in NOVA to check.")

    def _gate_blocks(self, run_id: str, events: list[dict]) -> None:
        """Alert when a gate refused a call of this run (once per reason): the owner may have to do that step."""
        reasons = dict.fromkeys(r for r in map(loopguard.gate_block, events) if r)
        if not reasons:
            return
        told = {a["text"] for a in runs.alerts(self.db, [run_id]).get(run_id, []) if a["kind"] == "gate_block"}
        for reason in reasons:
            reason = re.sub(r"[<>`]", "", reason)[:300]  # it comes through the agent: keep markup out
            text = f"A gate blocked a command of this run, so that step was not done: {reason}"
            if text not in told:
                told.add(text)
                runs.append_event(self.db, run_id, "note", {"text": text, "jev": "gate_block", "alert": True})
                self.notify("A NOVA run needs a look", f"Run {run_id}: {text} Open Runs in NOVA to check.")

    def _supervise(self) -> None:
        """Every few minutes, ask Jev whether a running run needs the owner (never acts on it)."""
        if self.jev is None or self.cfg.jev_supervise == "off":
            return
        now = time.monotonic()
        every = float(self.cfg.jev_supervise_every_s)
        for run_id in list(self.active):
            due = self._watch_at.setdefault(run_id, now + every)
            if now < due or run_id in self._watching:
                continue
            self._watch_at[run_id] = now + every
            self._watching.add(run_id)
            task = asyncio.create_task(self._watch(run_id))
            self._timers.add(task)
            task.add_done_callback(lambda t, run_id=run_id: (self._timers.discard(t), self._watching.discard(run_id)))

    def _recent(self, events: list[dict]) -> str:
        lines = []
        for event in events[-60:]:
            data, kind = event["data"], event["kind"]
            if kind == "text":
                lines.append(("[subagent] " if data.get("parent") else "") + data.get("text", ""))
            elif kind == "tool_start":
                lines.append(f"[{data.get('tool')}] {data.get('arg') or ''}".strip())
            elif kind == "tool_end":
                lines.append(f"[{data.get('tool')} {'ok' if data.get('ok') else 'failed'}] "
                             f"{str(data.get('result') or '')[:300]}")
        return "\n".join(line for line in lines if line)

    async def _watch(self, run_id: str) -> None:
        run = runs.get_run(self.db, run_id)
        if run is None or run.status != "running":
            return
        events = runs.events_after(self.db, run_id, 0)
        recent = self._recent(events)
        if not recent.strip():
            return
        started = _parse_time(run.started_at)
        minutes = int((datetime.now(started.tzinfo) - started).total_seconds() // 60) if started else 0
        try:
            alerts = await self.jev.watch(run, recent, minutes, run.model or run.backend or "")
        except Exception:  # noqa: BLE001 - the supervisor only ever advises
            return
        run = runs.get_run(self.db, run_id)
        if run is None or run.status != "running":
            return
        sent = {e["data"].get("jev") for e in events if e["kind"] == "note" and e["data"].get("alert")}
        for alert in alerts:
            if alert.kind in sent:
                continue
            sent.add(alert.kind)
            runs.append_event(self.db, run_id, "note",
                              {"text": f"Jev: this run {alert.text}.", "jev": alert.kind, "alert": True})
            self.notify("A NOVA run needs a look", f"Run {run_id} {alert.text}. Open Runs in NOVA to check.")

    # -- schedules and the review queue --------------------------------------

    def _log(self, message: str) -> None:
        print(f"nova runner: {message}", file=sys.stderr, flush=True)

    def _chores(self) -> None:
        """Fire due schedules and queue reviews. Both only act in `nova` schedules mode."""
        now = time.monotonic()
        if self._chores_at is not None and now - self._chores_at < self.chores_every_s:
            return
        self._chores_at = now
        clock = datetime.now().astimezone()
        try:
            if not self._seeded:
                # listed in any mode, so the owner sees the next runs before the switch
                schedules.seed_chores(self.db, self.cfg, clock)
                self._seeded = True
            if not self.stopping:
                for fired in schedules.fire_due(self.db, self.cfg, clock, log=self._log):
                    self._log(f"schedule {fired.label}: queued")
                reviewq.poll(self.db, self.cfg, log=self._log, warned=self._warned)
        except Exception as exc:  # a bad schedule must never stop the runner
            self._log(f"schedules failed: {exc}")
        if self._swept_at is None or now - self._swept_at >= SWEEP_EVERY_S:
            self._swept_at = now
            try:
                removed = uploads.sweep(self.cfg.uploads_dir, self.db)
                if removed:
                    self._log(f"removed {len(removed)} attached file(s) no run needs any more")
            except Exception as exc:  # cleanup must never stop the runner
                self._log(f"cleaning up attached files failed: {exc}")

    # -- heartbeat ------------------------------------------------------------

    def _ollama_answers(self, timeout: float = 1) -> bool:
        try:
            httpx.get(f"{self.cfg.ollama_url}/api/tags", timeout=timeout, trust_env=False).raise_for_status()
        except httpx.HTTPError:
            return False
        return True

    def _probe(self) -> dict:
        ollama = self._ollama_up = self._ollama_answers()
        cfg = self.cfg
        if not ollama and cfg.llamacpp_url:  # the "ollama" backend (Claude Code on a local model) also runs on that server
            try:
                ollama = httpx.get(f"{cfg.llamacpp_url}/health", timeout=1, trust_env=False).status_code == 200
            except httpx.HTTPError:
                pass
        # which coding agents a machine has is its own choice: only those installed or named in nova.toml are
        # reported, so a missing one never reads as "not available" (a named but missing one does)
        agents = {
            "claude": (shutil.which(cfg.claude_bin) is not None, cfg.claude_bin != "claude"),
            "opencode": (os.access(cfg.runs_opencode_bin, os.X_OK), cfg.runs_opencode_explicit),
            "cursor": (shutil.which(cfg.cursor_bin) is not None, cfg.cursor_explicit),
            "codex": (shutil.which(cfg.codex_bin) is not None, cfg.codex_explicit),
        }
        return {"ollama": ollama, **{name: up for name, (up, named) in agents.items() if up or named}}

    def _opencode_models(self) -> list[str]:
        try:
            out = subprocess.run([self.cfg.runs_opencode_bin, "models"], capture_output=True,
                                 text=True, timeout=30).stdout
        except (OSError, subprocess.SubprocessError):
            return self._models
        found = [line.strip() for line in out.splitlines() if listed_model(line.strip())]
        return found or self._models

    async def _heartbeat(self) -> None:
        now = time.monotonic()
        if not self._info or now - self._info_at > INFO_EVERY_S:
            self._info = await asyncio.to_thread(self._probe)
            self._info_at = now
        if self.list_models and self._info.get("opencode") and (not self._models_at or now - self._models_at > MODELS_EVERY_S):
            if not self._models_at:  # opencode's first `models` starts its service and can take seconds: say we are alive first
                self._beat()
            self._models_at = now
            self._models = await asyncio.to_thread(self._opencode_models)
        self._beat()

    def _beat(self) -> None:
        runs.write_heartbeat(self.db, os.getpid(), len(self.active), {
            "backends": self._info, "pin": self.cfg.runs_pin,
            "models": {"claude": list(self.cfg.claude_models), "opencode": self._models,
                       "cursor": list(self.cfg.cursor_models), "codex": list(self.cfg.codex_models)},
            "max_parallel": self.cfg.runs_max_parallel, "draining": bool(self.stopping)})

    # -- one run --------------------------------------------------------------

    def _kill(self, run_id: str, reason: str) -> None:
        proc = self.procs.get(run_id)
        if proc is None or proc.returncode is not None:
            return
        first = run_id not in self.kill_reason
        if reason == "restart" or first:
            self.kill_reason[run_id] = reason
        if not first and reason != "restart":
            return
        _kill_group(proc.pid, signal.SIGTERM)

        async def hard_stop() -> None:
            await asyncio.sleep(self.kill_grace_s)
            if proc.returncode is None:
                _kill_group(proc.pid, signal.SIGKILL)

        timer = asyncio.create_task(hard_stop())
        self._timers.add(timer)
        timer.add_done_callback(self._timers.discard)

    def _workspace(self, run: runs.Run) -> Path:
        for candidate in (run.workspace, self.cfg.runs_workspace, Path.home()):
            if candidate and Path(candidate).is_dir():
                return Path(candidate)
        return Path.home()

    async def _attempt(self, run: runs.Run, backend: str) -> Attempt:
        run_dir = self.cfg.runs_dir / run.id
        run_dir.mkdir(parents=True, exist_ok=True)
        prompt = build_prompt(run)
        sid, why_not = resume_id(run, backend)
        if is_compact(run) and (sid is None or backend not in ("claude", "ollama")):
            # "/compact" only means something to a resumed Claude session: any other agent would take it as text
            return Attempt("error", NO_COMPACT, empty_summary())
        earlier: list[runs.Run] = []
        if run.follow_up and sid is None:
            # a reply with no session to resume: pass the conversation so far along as text
            for r in runs.thread(self.db, run.id) or []:
                if r.id == run.id:
                    break
                earlier.append(r)
        handover = runs.conversation_handover(earlier)
        if handover:
            prompt = f"{handover}\n\n{prompt}"
        if sid is None and backend != "local":
            prompt = f"{prompt}\n\n{ASK_RULE}"
        (run_dir / "prompt").write_text(prompt, encoding="utf-8")
        try:
            argv, env = agent_command(run, backend, self.cfg, run_dir)
        except RunRefused as exc:
            return Attempt("error", str(exc), empty_summary())
        model = model_for(run, backend, self.cfg)
        if (backend == "ollama" and self._ollama_up is False and not model.startswith("llamacpp/")
                and not await asyncio.to_thread(self._ollama_answers, 3)):  # the probe is up to a minute old
            return Attempt("error", f"Ollama is not answering at {self.cfg.ollama_url}, so {model} cannot run: "
                                    "start Ollama or pick a llamacpp/ model.", empty_summary())
        if handover:
            runs.append_event(self.db, run.id, "note", {"text": (
                f"Continuing on {backend}: {why_not or 'the earlier session cannot be used'}; the conversation "
                f"so far is passed along ({len(earlier)} earlier {"message" if len(earlier) == 1 else "messages"}).")})
        elif why_not:
            runs.append_event(self.db, run.id, "note", {"text": f"Starting fresh: {why_not}."})
        window = declared_window(env)
        if window:  # opencode never reports a window: for a local model NOVA set it itself
            runs.append_event(self.db, run.id, "usage", {"limit": window})
        if self._stop_asked(run.id):
            return Attempt("cancelled", None, empty_summary())
        # never write the status here: a Stop that arrived meanwhile must not be overwritten
        runs.update_run(self.db, run.id, backend=backend, model=model)
        stderr_path = run_dir / "stderr"
        with open(stderr_path, "wb") as stderr_fh:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=stderr_fh, cwd=self._workspace(run), env=env, start_new_session=True,
                    limit=STREAM_LIMIT)
            except OSError as exc:
                return Attempt("error", f"Could not start {argv[0]}: {exc.strerror or exc}", empty_summary())
        self.procs[run.id] = proc
        runs.update_run(self.db, run.id, agent_pid=proc.pid)
        try:
            proc.stdin.write(prompt.encode())  # type: ignore[union-attr]
            await proc.stdin.drain()  # type: ignore[union-attr]
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            proc.stdin.close()  # type: ignore[union-attr]

        stall = None
        err_seen, err_tail, err_checked = 0, "", 0.0  # how far stderr was read (opencode limit watch)
        if backend == "opencode":
            stall_kind = "ollama" if model.startswith(("ollama/", "llamacpp/")) else "opencode"
            stall = self.stall_s[stall_kind]
        parser = StreamParser(backend)
        started = last_flush = last_step = time.monotonic()
        first_output: float | None = None
        text = ""
        with open(run_dir / "raw.jsonl", "a", encoding="utf-8") as raw:
            while True:
                try:
                    line = await asyncio.wait_for(proc.stdout.readline(), timeout=0.25)  # type: ignore[union-attr]
                except TimeoutError:
                    line = None
                except ValueError:
                    line = b"\n"  # one line over the limit: skip it, keep reading
                if line == b"":
                    break
                now = time.monotonic()
                if line:
                    decoded = line.decode(errors="replace")
                    raw.write(decoded)
                    if decoded.strip() and first_output is None:
                        first_output = now
                    for kind, data in parser.feed(decoded):
                        last_step = now
                        if data.get("parent"):  # a sub-agent's: it can come in the middle of the agent's own words
                            runs.append_event(self.db, run.id, kind, data)
                            continue
                        if kind == "text":
                            text += data["text"]
                            continue
                        if text.strip():
                            runs.append_event(self.db, run.id, "text", {"text": text})
                        text = ""
                        runs.append_event(self.db, run.id, kind, data)
                if now - last_flush > OUTPUT_FLUSH_S:
                    last_flush = now
                    if text.strip():  # the live view shows the agent's words as they come
                        runs.append_event(self.db, run.id, "text", {"text": text})
                        text = ""
                    runs.update_run(self.db, run.id, output=parser.text, tool_count=parser.tool_count,
                                    session_id=parser.session_id or run.session_id)
                # only a run that never says anything is stuck: opencode reports a tool when it
                # ends, so a long command is silent too (the timeout covers that)
                if stall is not None and first_output is None and now - started > stall:
                    self._kill(run.id, "stall")
                if now - last_step > self.timeout_s:
                    self._kill(run.id, "timeout")
                if now - started > self.max_s:
                    self._kill(run.id, "max")
                # opencode logs the free usage limit to stderr and then hangs, even mid-run:
                # stop it at once so the run fails over instead of waiting for the timeout
                if backend == "opencode" and now - err_checked > ERR_CHECK_S:
                    err_checked = now
                    err_seen, err_tail = self._read_more(stderr_path, err_seen, err_tail)
                    if usage_limit(err_tail):
                        self._kill(run.id, "limit")
            code = await proc.wait()
        if text.strip():
            runs.append_event(self.db, run.id, "text", {"text": text})
        self.procs.pop(run.id, None)
        reason = self.kill_reason.pop(run.id, None)
        summary = parser.summary()
        stderr = stderr_path.read_text(encoding="utf-8", errors="replace").strip()[-2000:]
        if reason == "cancel":
            return Attempt("cancelled", None, summary, stderr)
        if reason == "restart":
            return Attempt("error", RESTART_ERROR, summary, stderr)
        if reason == "limit":
            return Attempt("error", OPENCODE_LIMIT, summary, stderr)
        if reason == "stall":
            kind = "ollama" if model.startswith(("ollama/", "llamacpp/")) else "opencode"
            return Attempt("error", f"opencode produced no output for {stall:g} s ({STALL_HINTS[kind]}).",
                           summary, stderr, stalled=True)
        if reason in ("timeout", "max"):
            if parser.answered and not summary.error:  # only something it left running kept it open
                self._notes(run.id, ["The agent had answered, but a command it started was still running in the "
                                     "background: NOVA stopped it."])
                return Attempt("finished", None, summary, stderr)
            said = (f"Stopped after {human_duration(self.timeout_s)} without any step." if reason == "timeout" else
                    f"Stopped after {human_duration(self.max_s)}, the longest a run may take ([runs] max_minutes).")
            return Attempt("error", said, summary, stderr, timed_out=True)
        if code == 0 and not summary.error:
            return Attempt("finished", None, summary, stderr)
        error = auth_error(backend, f"{summary.error or ''}\n{stderr}") \
            or summary.error or stderr or f"The agent exited with code {code} and no output."
        return Attempt("error", error, summary, stderr)

    @staticmethod
    def _read_more(path: Path, seen: int, tail: str) -> tuple[int, str]:
        """Bytes added to `path` since `seen`, kept with the end of what came before (a line may be split)."""
        try:
            size = path.stat().st_size
            if size <= seen:
                return seen, tail
            with open(path, "rb") as fh:
                fh.seek(seen)
                chunk = fh.read(size - seen).decode(errors="replace")
        except OSError:
            return seen, tail
        return size, (tail + chunk)[-ERR_TAIL_CHARS:]

    def _fallback(self, run: runs.Run, backend: str, attempt: Attempt) -> str | None:
        """One switch per run, only for runs left on `auto`."""
        if run.backend_choice != "auto" or self.cfg.runs_pin or attempt.status == "cancelled" or attempt.timed_out \
                or attempt.error in (RESTART_ERROR, NO_COMPACT) or self.stopping:
            return None
        if backend == "opencode" and (attempt.status == "error" or not attempt.summary.text.strip()):
            return "claude" if shutil.which(self.cfg.claude_bin) else None
        if backend == "claude" and attempt.status == "error" \
                and usage_limit(f"{attempt.error}\n{attempt.stderr}") \
                and os.access(self.cfg.runs_opencode_bin, os.X_OK):
            return "opencode"
        return None

    def _limit_seen(self, backend: str, attempt: Attempt) -> None:
        """Remember Claude's usage limit, so Jev does not start the next hard task on Claude."""
        text = f"{attempt.error or ''}\n{attempt.stderr or ''}"
        if backend == "claude" and attempt.status == "error" and usage_limit(text):
            with contextlib.suppress(OSError):
                jevmod.record_limit(self.cfg, text)

    def _stop_asked(self, run_id: str) -> bool:
        current = runs.get_run(self.db, run_id)
        return current is not None and current.status == "cancelling"

    async def _in_thread(self, fn, *args):
        """Git work, setup and tests can take minutes: off the event loop, on a connection of their own."""
        def work():
            db = open_db(self.cfg.db_path)
            try:
                return fn(db, *args)
            finally:
                db.close()
        return await asyncio.to_thread(work)

    def _notes(self, run_id: str, notes: list[str]) -> None:
        for text in notes:
            runs.append_event(self.db, run_id, "note", {"text": text})

    async def _project(self, run: runs.Run):
        """The change a project run works on, made ready. None when the run has no project;
        raises ProjectError when it cannot be made."""
        if not run.change_id:
            return None
        change = projects.get_change(self.db, run.change_id)
        project = projects.get_project(self.db, change.project_id) if change else None
        if change is None or project is None:
            raise projects.ProjectError("This run's project or change no longer exists.")
        if change.state != "open":
            raise projects.ProjectError(f"This run's change was already {change.state}.")
        if not change.folder.exists():
            self._notes(run.id, await self._in_thread(projects.prepare, change, project))
            change = projects.get_change(self.db, run.change_id)
        return change, project

    async def execute(self, run: runs.Run) -> None:
        try:
            try:
                work = await self._project(run)
            except projects.ProjectError as exc:
                finish_run(self.db, run.id, status="error", error=str(exc))
                return
            before = await asyncio.to_thread(projects.heads, *work) if work else {}
            run, fallback_model = await self._lane(run)
            backend = pick_backend(run, self.cfg)
            attempt = await self._attempt(run, backend)
            self._limit_seen(backend, attempt)
            target = None if self._stop_asked(run.id) else self._fallback(run, backend, attempt)
            if attempt.status == "error" and self._stop_asked(run.id):
                attempt.status, attempt.error = "cancelled", None
            if target:
                why = (attempt.error or "it returned no answer.").strip()
                if not why.endswith((".", "!", "?")):
                    why += "."
                runs.append_event(self.db, run.id, "note", {
                    "text": f"{backend} failed: {why} Trying again on {target}."})
                runs.update_run(self.db, run.id, fallback_from=backend, session_id=None, output="")
                run = runs.get_run(self.db, run.id)  # type: ignore[assignment]
                if target == "claude" and fallback_model:
                    run = replace(run, model_choice=fallback_model)
                backend = target
                attempt = await self._attempt(run, backend)
                self._limit_seen(backend, attempt)
            if work and not work[0].in_place:
                try:
                    self._notes(run.id, await self._in_thread(
                        projects.wrap_up, work[0], work[1], run.prompt, attempt.status == "finished" and not is_compact(run)))
                    await self._in_thread(projects.record_turn, work[0], work[1], run.id, before)
                except Exception as exc:  # noqa: BLE001 - the run's own result must still be recorded
                    self._notes(run.id, [f"Could not wrap up the change: {exc}"])
            s = attempt.summary
            finish_run(self.db, run.id, status=attempt.status, error=attempt.error, output=s.text,
                       session_id=s.session_id or run.session_id, cost_usd=s.cost_usd,
                       input_tokens=s.input_tokens, output_tokens=s.output_tokens, turns=s.turns,
                       tool_count=s.tool_count)
        except Exception as exc:  # a runner bug must not leave a run "running" forever
            finish_run(self.db, run.id, status="error", error=f"NOVA's runner failed: {exc}")
            raise
