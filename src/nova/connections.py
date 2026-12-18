"""Connections: is everything NOVA depends on alive, and if not, why.

Each probe answers a state (ok / warn / down / off) and a one-line detail. Probes run in parallel,
each with a time limit, and a result is reused until it is older than its probe's age limit (30 s for
local checks, 60 s for the MCP servers, which start a process each, 10 min for Tuya's cloud, the only
call that leaves the machine). Read-only: nothing here changes anything. Details never carry a token,
key, e-mail address or account id.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
from urllib.parse import urlparse
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx

from . import home, jev, runs, schedules
from .config import LOOPBACK_HOSTS, Config
from .net import Outbound

QUICK_S = 30
MCP_S = 60
TUYA_S = 600
LIMIT_S = 8.0  # a probe that has not answered by then is "down"
MCP_LIMIT_S = 25.0
RUNNER_STALE_S = 90


class Machine:
    """The live machine: commands, MCP servers over stdio."""

    def run(self, argv: list[str], timeout: float) -> tuple[int, str]:
        if not shutil.which(argv[0]) and not Path(argv[0]).exists():
            return 127, ""
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            return 124, ""
        return done.returncode, done.stdout

    def mcp_tools(self, name: str, spec: dict) -> list[str]:
        """Start an MCP server as Claude Code does and list its tools."""
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "nova-connections", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ]
        env = {**os.environ, **{k: str(v) for k, v in (spec.get("env") or {}).items()}}
        proc = subprocess.Popen([spec["command"], *spec.get("args", [])], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, env=env)
        try:
            out, _ = proc.communicate("\n".join(json.dumps(m) for m in messages) + "\n", timeout=MCP_LIMIT_S - 5)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise RuntimeError("no answer from the server") from None
        for line in out.splitlines():
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if message.get("id") == 2:
                if "error" in message:
                    raise RuntimeError(str(message["error"].get("message") or message["error"])[:120])
                return [t["name"] for t in (message.get("result") or {}).get("tools", [])]
        raise RuntimeError("no answer from the server")

    def which(self, program: str) -> bool:
        return shutil.which(program) is not None

    def now(self) -> float:
        return time.time()


Probe = tuple[str, str, str, float, Callable[[], Awaitable[tuple[str, str]]], float]


class Connections:
    def __init__(self, cfg: Config, db, outbound: Outbound, *, machine: Machine | None = None,
                 index_stale: Callable[[], bool] = lambda: False,
                 refresh_index: Callable[[], object] | None = None, claude_json: Path | None = None,
                 opencode_json: Path | None = None, jev_dir: Path | None = None, version: str = ""):
        self.cfg = cfg
        self.db = db
        self.out = outbound
        self.machine = machine or Machine()
        self.index_stale = index_stale
        self.refresh_index = refresh_index
        self.claude_json = claude_json or Path.home() / ".claude.json"
        self.opencode_json = opencode_json or Path.home() / ".config" / "opencode" / "opencode.json"
        self.jev_dirs = (jev_dir,) if jev_dir else cfg.jev_dirs
        self.version = version
        self.extra: list[Probe] = []  # tests add probes here
        self._cache: dict[str, tuple[float, dict]] = {}

    # -- helpers ---------------------------------------------------------------

    async def _get(self, url: str, **kw) -> httpx.Response:
        return await self.out.request("GET", url, reason="connections.check", timeout=LIMIT_S - 1, **kw)

    def _who(self, url: str | None) -> str:
        if not url:
            return "nowhere"
        return "NOVA" if f":{self.cfg.port}" in url else url

    # -- brains ----------------------------------------------------------------

    async def ollama(self) -> tuple[str, str]:
        try:
            loaded = (await self._get(f"{self.cfg.ollama_url}/api/ps")).json().get("models") or []
        except (httpx.HTTPError, ValueError) as exc:
            local = (urlparse(self.cfg.ollama_url).hostname or "") in LOOPBACK_HOSTS
            if local and not self.machine.which("ollama"):
                return "off", "not installed: https://ollama.com/download (scripts/install.sh does it)"
            if not local:
                return "down", f"not answering at {self.cfg.ollama_url} ({type(exc).__name__})"
            return "down", f"installed but not running: systemctl start ollama ({self.cfg.ollama_url}, {type(exc).__name__})"
        if not loaded:
            return "ok", "answering; no model loaded right now (one loads on first use)"
        return "ok", "loaded: " + ", ".join(m.get("name", "?") for m in loaded)

    async def llamacpp(self) -> tuple[str, str]:
        url = self.cfg.llamacpp_url
        try:
            response = await self._get(f"{url}/v1/models")
            response.raise_for_status()
            names = [m.get("id", "?") for m in response.json().get("data") or []]
        except (httpx.HTTPError, ValueError) as exc:
            start = ": systemctl --user start nova-llamacpp" if (urlparse(url).hostname or "") in LOOPBACK_HOSTS else ""
            return "down", f"not answering at {url} ({type(exc).__name__}){start}"
        return "ok", "answering; serves " + (", ".join(names) or "no model")

    async def claude(self) -> tuple[str, str]:
        code, text = await asyncio.to_thread(self.machine.run, [self.cfg.claude_bin, "auth", "status"], LIMIT_S - 1)
        if code == 127:  # only listed when installed or named in nova.toml: so this is a mistake
            return "down", f"configured at {self.cfg.claude_bin} but not found"
        try:
            auth = json.loads(text)
        except ValueError:
            return "down", "claude auth status gave no answer"
        if not auth.get("loggedIn"):
            return "down", "not logged in (run claude to log in; unattended runs need CLAUDE_CODE_OAUTH_TOKEN)"
        detail = f"logged in ({auth.get('authMethod', '?')})"
        if auth.get("loginExpiresAt"):
            detail += f", login valid until {str(auth['loginExpiresAt'])[:10]}"
        try:
            until = jev.claude_limited(self.cfg) or 0
        except (OSError, ValueError):
            until = 0
        if until > time.time():
            return "warn", f"usage limit until {time.strftime('%H:%M', time.localtime(until))}; runs use opencode meanwhile"
        return "ok", detail

    async def opencode(self) -> tuple[str, str]:
        code, text = await asyncio.to_thread(self.machine.run, [self.cfg.runs_opencode_bin, "--version"], LIMIT_S - 1)
        if code == 127:
            return "down", f"configured at {self.cfg.runs_opencode_bin} but not found"
        if code != 0:
            return "down", f"{self.cfg.runs_opencode_bin} does not answer --version"
        return "ok", f"version {text.strip()}, model {self.cfg.runs_opencode_model}"

    async def _cli(self, bin_: str) -> tuple[str, str]:
        code, text = await asyncio.to_thread(self.machine.run, [bin_, "--version"], LIMIT_S - 1)
        if code == 127:
            return "down", f"configured at {bin_} but not found"
        if code != 0:
            return "down", f"{bin_} does not answer --version"
        return "ok", f"version {text.strip()}"

    async def cursor(self) -> tuple[str, str]:
        return await self._cli(self.cfg.cursor_bin)

    async def codex(self) -> tuple[str, str]:
        return await self._cli(self.cfg.codex_bin)

    # -- services --------------------------------------------------------------

    async def nova(self) -> tuple[str, str]:
        return "ok", f"version {self.version}, serving this page on port {self.cfg.port}"

    async def runner(self) -> tuple[str, str]:
        beat = runs.read_heartbeat(self.db)
        if beat is None:  # the first heartbeat waits for the agents' probes: ask systemd whether it is running
            code, out = await asyncio.to_thread(self.machine.run, ["systemctl", "--user", "is-active", "nova-runner"], 5)
            if code == 0 and out.strip() == "active":
                return "warn", "starting: the service is running and has not written its first heartbeat yet"
            return "down", "not running (systemctl --user start nova-runner)"
        if beat["age_s"] > RUNNER_STALE_S:
            return "down", f"last heartbeat {int(beat['age_s'])} s ago"
        most = (beat.get("info") or {}).get("max_parallel", self.cfg.runs_max_parallel)
        return "ok", f"{beat['slots_in_use']} of {most} slots in use"

    async def headroom(self) -> tuple[str, str]:
        try:
            answer = (await self._get(self.cfg.connections_headroom_url)).json()
        except (httpx.HTTPError, ValueError):
            return "warn", "not answering; sessions go straight to Anthropic (no compression)"
        if answer.get("status") == "healthy":
            return "ok", f"healthy (version {answer.get('version', '?')})"
        return "warn", f"answers but says {answer.get('status')}"

    # -- integrations ----------------------------------------------------------

    async def home_assistant(self) -> tuple[str, str]:
        hc = home.read_config(self.cfg)
        if hc is None:
            return "off", "not connected (connect it in the Home room)"
        try:
            found = await home.status(self.out, hc)
            entities = await home.list_entities(self.out, hc)
        except home.HomeError as exc:
            return "down", str(exc)
        off = sum(1 for e in entities if e["controllable"] and e["state"] == "unavailable")
        return "ok", (f"version {found['version']}"
                      + (f"; {off} devices unavailable in Home Assistant" if off else ""))

    async def tuya(self) -> tuple[str, str]:
        keys = home.read_tuya(self.cfg)
        if keys is None:
            return "off", "no Tuya cloud keys: camera pan/tilt is off"
        try:
            await home.TuyaCloud(self.out)._access_token(keys)  # a fresh client: always asks Tuya
        except home.HomeError as exc:
            return "down", str(exc)
        return "ok", "Tuya's cloud issues tokens: pan/tilt works"

    async def vault(self) -> tuple[str, str]:
        vault = self.cfg.vault_dir
        if vault is None:
            return "off", "no vault configured"
        if not vault.is_dir() or not os.access(vault, os.R_OK | os.X_OK):
            return "down", f"{vault} is not readable"
        if self.index_stale():
            if self.refresh_index is None:
                return "warn", "readable; NOVA's index is behind the notes (it refreshes on the next graph load)"
            # agents add notes and facts all day, so being behind is normal: catch up (about 40 ms)
            try:
                self.refresh_index()
            except Exception as exc:  # noqa: BLE001 - shown to the owner
                return "warn", f"readable, but NOVA could not refresh its index: {exc}"
            return "ok", "readable; NOVA's index was behind the notes and is up to date now"
        return "ok", "readable; NOVA's index is up to date"

    async def jev(self) -> tuple[str, str]:
        if not jev.api_key(self.cfg):
            return "off", "no TypeSafe key (TYPESAFE_API_KEY, or [jev] env_file)"
        newest = None
        for name in ("gate", "turn", "memory", "jevq", "review"):
            path = next((d / f"{name}.jsonl" for d in self.jev_dirs if (d / f"{name}.jsonl").is_file()),
                        self.jev_dirs[0] / f"{name}.jsonl")
            try:
                with path.open("rb") as handle:
                    handle.seek(max(0, path.stat().st_size - 8192))
                    lines = handle.read().decode("utf-8", "replace").splitlines()
            except OSError:
                continue
            for line in reversed(lines):
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if entry.get("called"):
                    if newest is None or str(entry.get("ts")) > str(newest[1].get("ts")):
                        newest = (name, entry)
                    break
        if newest is None:
            return "warn", "no decision logged yet"
        name, entry = newest
        when = str(entry.get("ts", "?")).replace("T", " ")[:16]
        if entry.get("error"):
            return "down", f"the last call ({name}, {when}) failed: {entry['error']}"
        return "ok", f"last decision {when} ({name}, {entry.get('latency_ms', '?')} ms)"

    # -- agent tools -----------------------------------------------------------

    def _mcp_servers(self) -> dict[str, dict]:
        try:
            servers = json.loads(self.claude_json.read_text(encoding="utf-8")).get("mcpServers") or {}
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in servers.items() if isinstance(v, dict) and v.get("command")}

    def _in_opencode(self) -> set[str]:
        try:
            return set((json.loads(self.opencode_json.read_text(encoding="utf-8")).get("mcp") or {}).keys())
        except (OSError, ValueError):
            return set()

    def _points(self, name: str, spec: dict) -> str:
        """Where a server's calls go, read from its command and environment, never from its name."""
        command = " ".join([str(spec.get("command", "")), *map(str, spec.get("args") or [])])
        if command.rstrip().endswith("nova-mcp.py"):
            return "NOVA's tools"
        urls = [str(v) for v in (spec.get("env") or {}).values() if str(v).startswith(("http://", "https://"))]
        return " and ".join(f"→ {self._who(u)}" for u in urls) if urls else "its own server"

    def _mcp_probe(self, name: str, spec: dict):
        async def probe() -> tuple[str, str]:
            tools = await asyncio.to_thread(self.machine.mcp_tools, name, spec)
            where = "also in opencode" if name in self._in_opencode() else "not in opencode"
            return "ok", f"{len(tools)} tools; {self._points(name, spec)}; {where}"
        return probe

    # -- running ---------------------------------------------------------------

    def _agent_probes(self) -> list[Probe]:
        """Only the coding agents this machine has (or that nova.toml names): which ones it uses is its own choice."""
        cfg, which = self.cfg, self.machine.which
        wanted = [
            ("claude", "Claude Code", self.claude, cfg.claude_bin != "claude" or which(cfg.claude_bin)),
            ("opencode", "opencode", self.opencode, cfg.runs_opencode_explicit or which(cfg.runs_opencode_bin)),
            ("cursor", "Cursor", self.cursor, cfg.cursor_explicit or which(cfg.cursor_bin)),
            ("codex", "Codex", self.codex, cfg.codex_explicit or which(cfg.codex_bin)),
        ]
        found = [(pid, name, run) for pid, name, run, here in wanted if here]
        if not found:
            async def none() -> tuple[str, str]:
                return "off", "none installed: scripts/install.sh --agents opencode (or claude, cursor, codex)"
            return [("agents", "Brains", "Coding agents", QUICK_S, none, LIMIT_S)]
        return [(pid, "Brains", name, QUICK_S, run, LIMIT_S) for pid, name, run in found]

    def probes(self) -> list[Probe]:
        quick = [
            ("ollama", "Brains", "Ollama", QUICK_S, self.ollama, LIMIT_S),
            *([("llamacpp", "Brains", "llama.cpp server", QUICK_S, self.llamacpp, LIMIT_S)]
              if self.cfg.llamacpp_url else []),
            *self._agent_probes(),
            ("nova", "Services", "NOVA core", QUICK_S, self.nova, LIMIT_S),
            ("runner", "Services", "NOVA runner", QUICK_S, self.runner, LIMIT_S),
            *([("headroom", "Services", "Headroom proxy", QUICK_S, self.headroom, LIMIT_S)]
              if self.cfg.connections_headroom_url else []),
            *([("home-assistant", "Integrations", "Home Assistant", QUICK_S, self.home_assistant, LIMIT_S),
               ("tuya", "Integrations", "Tuya cloud", TUYA_S, self.tuya, LIMIT_S)]
              if self.cfg.home_enabled else []),
            ("vault", "Integrations", "Obsidian vault", QUICK_S, self.vault, LIMIT_S),
            ("jev", "Integrations", "Jev", QUICK_S, self.jev, LIMIT_S),
        ]
        tools = [(f"mcp:{name}", "Agent tools", name, MCP_S, self._mcp_probe(name, spec), MCP_LIMIT_S)
                 for name, spec in self._mcp_servers().items()]
        return quick + tools + self.extra

    async def _one(self, probe: Probe, fresh: bool) -> dict:
        pid, group, name, max_age, run, limit = probe
        now = self.machine.now()
        cached = self._cache.get(pid)
        if cached and not fresh and now - cached[0] < max_age and (pid != "runner" or cached[1]["state"] == "ok"):
            return cached[1]  # a runner that is not ok is asked again: it may have just started
        started = time.monotonic()
        try:
            state, detail = await asyncio.wait_for(run(), limit)
        except TimeoutError:
            state, detail = "down", f"no answer within {limit:g} s"
        except Exception as exc:  # one broken probe must not hide the others
            state, detail = "down", f"{type(exc).__name__}: {exc}"[:200]
        result = {"id": pid, "group": group, "name": name, "state": state, "detail": detail,
                  "ms": int((time.monotonic() - started) * 1000), "checked_at": now}
        self._cache[pid] = (now, result)
        return result

    def latest(self) -> list[dict]:
        """The last result of every probe that has run, without probing again (the Overview's verdict)."""
        return [result for _, result in self._cache.values()]

    async def check(self, fresh: bool = False) -> dict:
        found = await asyncio.gather(*(self._one(p, fresh) for p in self.probes()))
        return {"checked_at": self.machine.now(), "connections": list(found)}
