"""Spot an agent going round in circles from its tool events, without a model.

Fed with a run's events (`runs.events_after`). Every backend writes a `tool_start` and a `tool_end` per call
(opencode reports a call only when it has ended, so both come together), so the guard counts polls at the
start and failures at the end, matching them by id.
"""

from __future__ import annotations

import re

SLEEP_ONLY = re.compile(r"sleep\s+[\d.]+[smhd]?\s*;?")
SLEEP_IN = re.compile(r"(?:^|[;&|(]\s*)sleep\s+\d")
SHELLS = ("bash", "shell", "sh")
GATES = ("Blocked: writes to the Claude skills folders", "Blocked: this is a NOVA run",  # the gates' own words
         "Blocked by a fixed rule:", "Jev command check:")
BLOCKED = re.compile(r"(?:PreToolUse:[\w.-]+ hook error: )?((?:%s).*)" % "|".join(map(re.escape, GATES)), re.S)


def gate_block(event: dict) -> str | None:
    """Why one of NOVA's gates refused this call (the skills gate, the restart guard, the command check), else None."""
    data = event["data"]
    if event["kind"] != "tool_end" or data.get("ok"):
        return None
    m = BLOCKED.match(str(data.get("result") or "").strip())
    return " ".join(m.group(1).split()) if m else None


def is_wait(tool: str, arg: str) -> bool:
    name = tool.lower()
    return ("wait" in name or "sleep" in name) or (name in SHELLS and bool(SLEEP_ONLY.fullmatch(arg.strip())))


class Guard:
    def __init__(self, repeat: int) -> None:
        self.repeat = repeat
        self.hit: set[str] = set()
        self.tool: dict[str, str] = {}  # kind -> the tool that looped
        self._calls: dict[str, tuple[str, str, str]] = {}  # tool id -> (tool, arg, sub-agent), until it ends
        self._fails: dict[tuple[str, str, str], tuple[str, int]] = {}  # signature -> (last result, streak)
        self._poll: tuple[str, str, str] | None = None
        self._polls = 0
        self._waited = False

    def feed(self, events: list[dict]) -> list[str]:
        """The loop kinds these events newly show (each kind once per guard)."""
        found: list[str] = []
        if self.repeat <= 0:
            return found
        for event in events:
            data = event["data"]
            who = str(data.get("parent") or "")  # two sub-agents making the same call are no loop
            if event["kind"] == "tool_start":
                tool, arg = str(data.get("tool") or ""), str(data.get("arg") or "")
                self._calls[str(data.get("id"))] = (tool, arg, who)
                if is_wait(tool, arg):
                    self._waited = True
                    continue
                sig = (tool, arg, who)
                again = sig == self._poll and (self._waited or SLEEP_IN.search(arg) is not None)
                self._polls = self._polls + 1 if again else 1
                self._poll, self._waited = sig, False
                if self._polls >= self.repeat:
                    found.append("loop_poll")
                    self.tool.setdefault("loop_poll", tool)
            elif event["kind"] == "tool_end":
                sig = self._calls.pop(str(data.get("id")), (str(data.get("tool") or ""), "", who))
                if data.get("ok"):
                    self._fails.pop(sig, None)
                    continue
                result = str(data.get("result") or "")
                last, streak = self._fails.get(sig, (None, 0))
                streak = streak + 1 if last == result else 1
                self._fails[sig] = (result, streak)
                if streak >= self.repeat:
                    found.append("loop_fail")
                    self.tool.setdefault("loop_fail", sig[0])
        new = [kind for kind in dict.fromkeys(found) if kind not in self.hit]
        self.hit.update(new)
        return new
