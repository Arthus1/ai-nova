"""Turn an agent CLI's JSON stream into NOVA run events and a summary.

Four formats arrive on stdout: Claude Code's stream-json, opencode's `run --format json`, Cursor's
stream-json and Codex's `exec --json`. The runner names the backend; without a name the first two are told
apart by their shape.
"""

from __future__ import annotations

import json
import re
import textwrap
from dataclasses import dataclass

ARG_KEYS = ("command", "file_path", "filePath", "path", "pattern", "query", "url", "description")
ARG_CHARS = 160
RESULT_CHARS = 2000
REPORT_CHARS = 20000  # a sub-agent's final report
INPUT_CHARS = 4000  # a tool's full input, for the live run view
OPENCODE_TYPES = {"step_start", "step_finish", "tool_use", "text", "error", "reasoning"}

Event = tuple[str, dict]


@dataclass
class Summary:
    session_id: str | None
    text: str
    cost_usd: float | None
    input_tokens: int
    output_tokens: int
    turns: int
    tool_count: int
    model: str | None
    error: str | None


# opencode names an MCP tool "<server>_<tool>"; NOVA's own tools are recognised by their families
_OPENCODE_TOOL = re.compile(r"^[\w.-]+?_((?:memory|skill|home|kitchen|media)_\w+)$")


def _int(value: object) -> int:
    return max(0, value) if isinstance(value, int) and not isinstance(value, bool) else 0


def short_tool(name: str) -> str:
    if name.startswith("mcp__"):
        return name.rsplit("__", 1)[-1]
    found = _OPENCODE_TOOL.match(name)
    return found.group(1) if found else name


def tool_arg(tool: str, args: dict) -> str:
    """The one argument worth showing next to a step."""
    if not isinstance(args, dict):
        return ""
    for key in ARG_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value:
            return value[:ARG_CHARS]
    for value in args.values():
        if isinstance(value, str) and value:
            return value[:ARG_CHARS]
    return ""


def tool_input(args: object) -> str:
    try:
        text = json.dumps(args, ensure_ascii=False, indent=1)
    except (TypeError, ValueError):
        text = str(args)
    return text


def result_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(block.get("text", "")) for block in content if isinstance(block, dict))
    return "" if content is None else str(content)


# what Claude Code wraps a sub-agent's report in, for the main agent
_REPORT_HEAD = re.compile(r"\A.{0,2000}?The report follows:\n", re.S)
_REPORT_TAIL = re.compile(r"\nagentId: \S+ \(use SendMessage.*\Z", re.S)


def agent_report(text: str) -> str:
    return textwrap.dedent(_REPORT_TAIL.sub("", _REPORT_HEAD.sub("", text))).strip()


class StreamParser:
    def __init__(self, backend: str | None = None) -> None:
        self.backend = backend
        self.session_id: str | None = None
        self.text = ""
        self.cost: float | None = None
        self.input_tokens = 0
        self.output_tokens = 0
        self.turns = 0
        self.tool_count = 0
        self.model: str | None = None
        self.error: str | None = None
        self.final_result = ""
        self._tools: dict[str, str] = {}
        self._streamed: set[str] = set()
        self._message: str | None = None
        self._turn = ""  # Cursor: the words of the current turn so far
        self.answered = False  # Claude: the agent gave its result, has not gone on since, and waits for no sub-agent
        self._gap = False  # Claude: a new message began, so its words start a new paragraph
        self._background: dict[str, str | None] = {}  # background Agent calls still going -> the call they are in
        self._said: dict[str, str] = {}  # Agent call -> its sub-agent's latest words
        self._usage_seen: set[str] = set()  # Claude: messages whose usage was already sent

    # -- helpers ------------------------------------------------------------

    def _say(self, text: str, out: list[Event]) -> None:
        self.text += text
        out.append(("text", {"text": text}))

    def _start(self, tool_id: str, name: str, args: object, out: list[Event], parent: str | None = None) -> None:
        tool = short_tool(name)
        if parent is None:
            self.tool_count += 1
        self._tools[tool_id] = tool
        full = tool_input(args)
        text = full if len(full) <= INPUT_CHARS else full[:INPUT_CHARS] + "…"
        size = {"chars": len(full)} if text != full else {}
        out.append(("tool_start", {"id": tool_id, "tool": tool,
                                   "arg": tool_arg(tool, args if isinstance(args, dict) else {}),
                                   "input": text, **size, **({"parent": parent} if parent else {})}))

    def _end(self, tool_id: str, content: object, failed: bool, out: list[Event], parent: str | None = None) -> None:
        tool = self._tools.pop(tool_id, "tool")
        result = result_text(content)
        if tool in ("Agent", "Task"):
            result = agent_report(result)
        full, result = len(result), result[:REPORT_CHARS if tool in ("Agent", "Task") else RESULT_CHARS]
        out.append(("tool_end", {"id": tool_id, "tool": tool, "ok": not failed, "result": result,
                                 **({"chars": full} if full > len(result) else {}),
                                 **({"parent": parent} if parent else {})}))

    # -- formats ------------------------------------------------------------

    def _opencode(self, ev: dict, out: list[Event]) -> None:
        sid = ev.get("sessionID")
        if isinstance(sid, str) and sid:
            self.session_id = sid
        part = ev.get("part") or {}
        kind = ev.get("type")
        if kind == "text" and part.get("text"):
            self._say(("\n\n" if self.text else "") + str(part["text"]), out)
        elif kind == "tool_use":
            state = part.get("state") or {}
            call = str(part.get("callID") or part.get("id") or self.tool_count)
            self._start(call, str(part.get("tool") or "tool"), state.get("input") or {}, out)
            if state.get("status") in ("completed", "error"):
                self._end(call, state.get("output") or state.get("error") or "",
                          state.get("status") == "error", out)
        elif kind == "step_finish":
            self.turns += 1
            out.append(("turn", {}))
            try:
                self.cost = (self.cost or 0.0) + float(part.get("cost") or 0)
            except (TypeError, ValueError):
                pass
            tokens = part.get("tokens") or {}
            cache = tokens.get("cache") or {}
            self.input_tokens += int(tokens.get("input") or 0) + int(cache.get("read") or 0) \
                + int(cache.get("write") or 0)
            self.output_tokens += int(tokens.get("output") or 0)
            out.append(("usage", {"input": _int(tokens.get("input")), "cache_read": _int(cache.get("read")),
                                  "cache_write": _int(cache.get("write")), "output": _int(tokens.get("output"))}))
        elif kind == "error":
            err = ev.get("error") or part
            message = None
            if isinstance(err, dict):
                message = (err.get("data") or {}).get("message") or err.get("message") or err.get("name")
            self.error = str(message or err or "opencode reported an error")

    def _cursor_say(self, ev: dict, out: list[Event]) -> None:
        """Cursor sends partial deltas (with timestamp_ms), then each turn's text so far, then all of it:
        only what was not said yet is kept."""
        said = "".join(str(b.get("text") or "") for b in (ev.get("message") or {}).get("content") or []
                       if isinstance(b, dict) and b.get("type") == "text")
        if not said:
            return
        first = not self._turn
        if "timestamp_ms" in ev:
            new = said
            self._turn += said
        elif self._turn and said.startswith(self._turn):
            new, self._turn = said[len(self._turn):], said
        elif self.text and said.startswith(self.text):
            new, self._turn = said[len(self.text):], said
        else:
            new = said
            self._turn += said
        if first:
            self.turns += 1
            out.append(("turn", {}))
        if new:
            self._say(new, out)

    def _cursor(self, ev: dict, out: list[Event]) -> None:
        sid = ev.get("session_id")
        if isinstance(sid, str) and sid:
            self.session_id = sid
        kind = ev.get("type")
        if kind == "system" and ev.get("subtype") == "init":
            self.model = ev.get("model") or self.model
        elif kind == "assistant":
            self._cursor_say(ev, out)
        elif kind == "tool_call":
            call = ev.get("tool_call") or {}
            key = next((k for k in call if k.endswith("ToolCall")), None)
            inner = call.get(key) if key else None
            if not isinstance(inner, dict):
                return
            args = inner.get("args") or {}
            name = key[:-len("ToolCall")] or "tool"  # type: ignore[index]
            if name == "mcp":
                name = str(args.get("toolName") or args.get("name") or "mcp")
                args = args.get("args") or {}
            call_id = str(ev.get("call_id") or ev.get("tool_call_id") or self.tool_count)
            if ev.get("subtype") == "started":
                self._turn = ""
                self._start(call_id, name, args, out)
            elif ev.get("subtype") == "completed":
                if call_id not in self._tools:
                    self._start(call_id, name, args, out)
                result = inner.get("result") or {}
                success = result.get("success") if isinstance(result.get("success"), dict) else {}
                failed = any(k in result for k in ("error", "failure", "rejected")) \
                    or success.get("exitCode") not in (None, 0)
                body = result.get("error") or result.get("failure") or success
                text = body.get("output") or body.get("content") or body.get("stdout") \
                    or body.get("message") if isinstance(body, dict) else body
                self._end(call_id, text or "", failed, out)
        elif kind == "result":
            self.final_result = str(ev.get("result") or "")
            if ev.get("is_error") or ev.get("subtype") not in (None, "success"):
                self.error = self.final_result or str(ev.get("subtype") or "Cursor reported an error")

    def _codex(self, ev: dict, out: list[Event]) -> None:
        kind = ev.get("type")
        if kind == "thread.started" and ev.get("thread_id"):
            self.session_id = str(ev["thread_id"])
        elif kind in ("item.started", "item.completed"):
            item = ev.get("item") or {}
            what, done = item.get("type"), kind == "item.completed"
            item_id = str(item.get("id") or self.tool_count)
            if what == "agent_message" and done and item.get("text"):
                self._say(("\n\n" if self.text else "") + str(item["text"]), out)
            elif what == "command_execution":
                if not done:
                    self._start(item_id, "shell", {"command": item.get("command") or ""}, out)
                else:
                    if item_id not in self._tools:
                        self._start(item_id, "shell", {"command": item.get("command") or ""}, out)
                    self._end(item_id, item.get("aggregated_output") or "",
                              item.get("status") == "failed" or item.get("exit_code") not in (None, 0), out)
            elif what == "file_change" and done:
                changes = [c for c in item.get("changes") or [] if isinstance(c, dict)]
                self._start(item_id, "edit", {"path": ", ".join(str(c.get("path")) for c in changes)}, out)
                self._end(item_id, "\n".join(f"{c.get('kind')} {c.get('path')}" for c in changes),
                          item.get("status") == "failed", out)
            elif what == "mcp_tool_call":
                if not done:
                    self._start(item_id, f"{item.get('server')}_{item.get('tool')}", item.get("arguments") or {}, out)
                else:
                    if item_id not in self._tools:
                        self._start(item_id, f"{item.get('server')}_{item.get('tool')}",
                                    item.get("arguments") or {}, out)
                    failed = item.get("status") == "failed" or bool(item.get("error"))
                    self._end(item_id, item.get("error") or item.get("result") or "", failed, out)
            elif what == "web_search" and done:
                self._start(item_id, "web_search", {"query": item.get("query") or ""}, out)
                self._end(item_id, "", False, out)
        elif kind == "turn.completed":
            self.turns += 1
            out.append(("turn", {}))
            usage = ev.get("usage") or {}
            self.input_tokens += int(usage.get("input_tokens") or 0)
            self.output_tokens += int(usage.get("output_tokens") or 0)
            self.error = None  # an `error` event before it was a retry that worked
        elif kind == "turn.failed":
            err = ev.get("error") or {}
            self.error = str(err.get("message") if isinstance(err, dict) else err) or "Codex reported an error"
        elif kind == "error" and ev.get("message"):
            self.error = str(ev["message"])

    def _claude_results(self, ev: dict, out: list[Event], parent: str | None = None) -> None:
        for block in (ev.get("message") or {}).get("content") or []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                call = str(block.get("tool_use_id"))
                if call in self._background:  # only "launched": the call ends when its sub-agent does
                    self._background[call] = parent
                else:
                    self._end(call, block.get("content"), bool(block.get("is_error")), out, parent)

    def _claude_subagent(self, ev: dict, parent: str, out: list[Event]) -> None:
        """What a sub-agent does and says: events that name the Agent call it belongs to. They are no part of
        the run's answer or step count."""
        if ev.get("type") == "user":
            self._claude_results(ev, out, parent)
        elif ev.get("type") == "assistant":
            for block in (ev.get("message") or {}).get("content") or []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and block.get("text"):
                    self._said[parent] = block["text"]
                    out.append(("text", {"text": block["text"], "parent": parent}))
                elif block.get("type") == "tool_use":
                    self._start(str(block.get("id")), str(block.get("name") or "tool"), block.get("input"), out, parent)

    def _claude_task(self, ev: dict, out: list[Event]) -> None:
        """A background sub-agent was launched, or is done."""
        call = str(ev.get("tool_use_id"))
        if ev["subtype"] == "task_started":
            if ev.get("task_type") == "local_agent" and ev.get("is_backgrounded"):
                self._background[call] = None
        elif call in self._background:
            parent = self._background.pop(call)
            self._end(call, self._said.get(call) or ev.get("summary") or "", ev.get("status") != "completed", out, parent)

    def _claude(self, ev: dict, out: list[Event]) -> None:
        sid = ev.get("session_id")
        if isinstance(sid, str) and sid:
            self.session_id = sid
        if ev.get("parent_tool_use_id"):
            self._claude_subagent(ev, str(ev["parent_tool_use_id"]), out)
            return
        kind = ev.get("type")
        if kind in ("assistant", "stream_event"):
            self.answered = False
        if kind == "system" and ev.get("subtype") == "init":
            self.model = ev.get("model") or self.model
        elif kind == "system" and ev.get("subtype") in ("task_started", "task_notification"):
            self._claude_task(ev, out)
        elif kind == "system" and ev.get("subtype") == "compact_boundary":
            meta = ev.get("compact_metadata")
            held = _int(meta.get("pre_tokens")) if isinstance(meta, dict) else 0
            out.append(("note", {"compact": True, "text": "The agent summarised the conversation so far to free "
                                 "its context" + (f" (it held {held:,} tokens)." if held else ".")}))
        elif kind == "stream_event":
            inner = ev.get("event") or {}
            if inner.get("type") == "message_start":
                self._message = (inner.get("message") or {}).get("id")
                self._gap = bool(self.text)
            elif inner.get("type") == "content_block_delta":
                delta = inner.get("delta") or {}
                if delta.get("type") == "text_delta" and delta.get("text"):
                    if self._message:
                        self._streamed.add(self._message)
                    self._say(("\n\n" if self._gap else "") + delta["text"], out)
                    self._gap = False
        elif kind == "assistant":
            message = ev.get("message") or {}
            for block in message.get("content") or []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and block.get("text") \
                        and message.get("id") not in self._streamed:
                    self._say(block["text"], out)
                elif block.get("type") == "tool_use":
                    self._start(str(block.get("id")), str(block.get("name") or "tool"),
                                block.get("input"), out)
            usage = message.get("usage")
            mid = message.get("id")
            if isinstance(usage, dict) and isinstance(mid, str) and mid not in self._usage_seen:
                self._usage_seen.add(mid)
                out.append(("usage", {"input": _int(usage.get("input_tokens")),
                                      "cache_read": _int(usage.get("cache_read_input_tokens")),
                                      "cache_write": _int(usage.get("cache_creation_input_tokens")),
                                      "output": _int(usage.get("output_tokens"))}))
        elif kind == "user":
            self._claude_results(ev, out)
        elif kind == "result":
            self.answered = not self._background
            self.turns = int(ev.get("num_turns") or self.turns or 0)
            for key in ("total_cost_usd", "cost_usd"):
                if ev.get(key) is not None:
                    try:
                        self.cost = float(ev[key])
                    except (TypeError, ValueError):
                        pass
                    break
            usage = ev.get("usage") or {}
            self.input_tokens = sum(int(usage.get(key) or 0) for key in (
                "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
            self.output_tokens = int(usage.get("output_tokens") or 0)
            self.final_result = str(ev.get("result") or "")
            window = self._window(ev.get("modelUsage"))
            if window:
                out.append(("usage", {"limit": window}))
            if ev.get("is_error"):
                self.error = self.final_result or ev.get("subtype") or "the agent reported an error"
            elif ev.get("subtype") not in (None, "success"):
                self.error = self.final_result or str(ev.get("subtype"))

    def _window(self, usage: object) -> int | None:
        """The context window of the main model in a result's `modelUsage`."""
        if not isinstance(usage, dict):
            return None
        model = self.model or ""
        pick = [v for k, v in usage.items() if model and (k.startswith(model) or model.startswith(k))]
        pick = pick or (list(usage.values()) if len(usage) == 1 else [])
        window = pick[0].get("contextWindow") if pick and isinstance(pick[0], dict) else None
        return window if isinstance(window, int) and not isinstance(window, bool) and window > 0 else None

    def feed(self, line: str) -> list[Event]:
        line = line.strip()
        if not line.startswith("{"):
            return []
        try:
            ev = json.loads(line)
        except ValueError:
            return []
        if not isinstance(ev, dict):
            return []
        out: list[Event] = []
        if self.backend == "cursor":
            self._cursor(ev, out)
        elif self.backend == "codex":
            self._codex(ev, out)
        elif "sessionID" in ev and ev.get("type") in OPENCODE_TYPES:
            self._opencode(ev, out)
        else:
            self._claude(ev, out)
        return out

    def summary(self) -> Summary:
        return Summary(
            session_id=self.session_id,
            text=self.text if self.text.strip() else self.final_result,
            cost_usd=self.cost,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            turns=self.turns,
            tool_count=self.tool_count,
            model=self.model,
            error=self.error,
        )
