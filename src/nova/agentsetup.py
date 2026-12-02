"""`nova agents status|install|uninstall`: wire NOVA's agent scripts (agents/) into this machine.

Targets:
  claude-code   the seven hook entries in ~/.claude/settings.json (agents/nova_hooks.py <event>)
  opencode      ~/.config/opencode/plugins/nova/index.ts (opencode 2; runs the same hooks)
  jevq          ~/.local/bin/jevq and ~/.local/bin/oc-continue
  local-agent   [runs] local_agent in NOVA's nova.toml (the local memory pass)
  mcp           MCP server `nova` (bin/nova-mcp.py: memory, skill, Home, kitchen and media tools) for every installed
                agent: ~/.claude.json, ~/.config/opencode/opencode.json, ~/.cursor/mcp.json, ~/.codex/config.toml.
                A `nova` entry that points somewhere else is left alone.

Every file that is changed is copied to <data_dir>/backups/agents-<time>/ first. Hook entries of another tool
that run a `*_hooks.py <event>` script for the same events are replaced, any other hook is left alone, and an
opencode plugin that runs such a script is moved into the backup folder (never deleted).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .config import DEFAULT_CONFIG_PATH, Config

AGENTS = Path(__file__).resolve().parents[2] / "agents"
TARGETS = ("claude-code", "opencode", "jevq", "local-agent", "mcp")
# (Claude Code event, matcher, the hook's own name)
HOOKS = (
    ("SessionStart", None, "session-start"),
    ("UserPromptSubmit", None, "prompt-submit"),
    ("PreToolUse", "Bash", "pre-bash"),
    ("PreToolUse", "Edit|Write|MultiEdit|NotebookEdit", "pre-edit"),
    ("PreToolUse", None, "pre-tool"),
    ("PostToolUse", None, "post-tool"),
    ("SessionEnd", None, "session-end"),
)
TIMEOUT_S = 15
_HOOK_COMMAND = re.compile(r"_hooks\.py\s+(" + "|".join(h[2] for h in HOOKS) + r")\b")
LINKS = {"jevq": "jevq.py", "oc-continue": "opencode/oc-continue.py"}
MCP_SERVER = AGENTS.parent / "bin" / "nova-mcp.py"


@dataclass(frozen=True)
class Paths:
    claude_settings: Path
    opencode_plugins: Path
    bin_dir: Path
    nova_toml: Path
    backups: Path
    agents: Path = AGENTS
    # where each installed agent keeps its MCP servers; an agent that is not installed is left out
    mcp_configs: tuple[tuple[str, Path], ...] = ()
    mcp_server: Path = MCP_SERVER

    @classmethod
    def default(cls, cfg: Config) -> "Paths":
        home = Path.home()
        claude_dir = Path(os.environ["CLAUDE_CONFIG_DIR"]) if os.environ.get("CLAUDE_CONFIG_DIR") else home
        codex_dir = Path(os.environ["CODEX_HOME"]) if os.environ.get("CODEX_HOME") else home / ".codex"
        configs = {"claude": (claude_dir / ".claude.json", cfg.claude_bin),
                   "opencode": (home / ".config" / "opencode" / "opencode.json", cfg.runs_opencode_bin),
                   "cursor": (home / ".cursor" / "mcp.json", cfg.cursor_bin),
                   "codex": (codex_dir / "config.toml", cfg.codex_bin)}
        installed = tuple((agent, path) for agent, (path, binary) in configs.items()
                          if path.is_file() or shutil.which(binary))
        return cls(claude_settings=cfg.claude_home / "settings.json",
                   opencode_plugins=home / ".config" / "opencode" / "plugins",
                   bin_dir=home / ".local" / "bin",
                   nova_toml=Path(os.environ.get("NOVA_CONFIG") or DEFAULT_CONFIG_PATH),
                   backups=cfg.data_dir / "backups", mcp_configs=installed)


def hook_command(paths: Paths, name: str) -> str:
    return f"python3 {paths.agents / 'nova_hooks.py'} {name}"


# -- reading the machine ------------------------------------------------------------

def _settings(paths: Paths) -> dict:
    try:
        return json.loads(paths.claude_settings.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _hook_entries(settings: dict) -> list[tuple[str, str]]:
    """(event, command) of every hook entry that runs a *_hooks.py script for one of NOVA's hook names."""
    found = []
    for event, groups in (settings.get("hooks") or {}).items():
        for group in groups if isinstance(groups, list) else []:
            for hook in group.get("hooks", []) if isinstance(group, dict) else []:
                command = str(hook.get("command", ""))
                if _HOOK_COMMAND.search(command):
                    found.append((event, command))
    return found


def _nova_plugin(paths: Paths) -> Path:
    """opencode 2 loads a local plugin from a folder: plugins/<name>/index.ts."""
    return paths.opencode_plugins / "nova" / "index.ts"


def _old_nova_plugin(paths: Paths) -> Path:
    """Where the opencode 1 plugin lived; opencode 2 cannot load it."""
    return paths.opencode_plugins / "nova.ts"


def _other_plugins(paths: Paths) -> list[Path]:
    """Other opencode plugins that run a *_hooks.py script (they would run the hooks twice), including
    NOVA's own opencode 1 plugin file."""
    if not paths.opencode_plugins.is_dir():
        return []
    found = []
    candidates = sorted(paths.opencode_plugins.glob("*.ts")) + sorted(paths.opencode_plugins.glob("*/index.ts"))
    for plugin in candidates:
        if plugin == _nova_plugin(paths):
            continue
        try:
            if "_hooks.py" in plugin.read_text(encoding="utf-8"):
                found.append(plugin)
        except OSError:
            continue
    return found


def _local_agent_line(paths: Paths) -> str | None:
    try:
        text = paths.nova_toml.read_text(encoding="utf-8")
    except OSError:
        return None
    found = re.search(r'(?m)^local_agent\s*=\s*"([^"]*)"', text)
    return found.group(1) if found else None


def status(paths: Paths) -> dict[str, dict]:
    """Per target: `state` nova | other | none, and what it points at."""
    out: dict[str, dict] = {}
    entries = _hook_entries(_settings(paths))
    mine = {hook_command(paths, h[2]) for h in HOOKS}
    commands = {c for _, c in entries}
    state = "nova" if commands and commands <= mine and len(commands) == len(HOOKS) else "other" if commands else "none"
    out["claude-code"] = {"state": state, "detail": sorted(commands - mine) or sorted(commands)}
    plugin, others = _nova_plugin(paths), _other_plugins(paths)
    out["opencode"] = {"state": "nova" if plugin.is_file() and not others else "other" if others else "none",
                       "detail": [str(p) for p in others] or ([str(plugin)] if plugin.is_file() else [])}
    links = {}
    for name, rel in LINKS.items():
        link = paths.bin_dir / name
        target = os.path.realpath(link) if link.exists() or link.is_symlink() else None
        links[name] = target
    ours = all(t == str((paths.agents / rel).resolve()) for t, rel in zip(links.values(), LINKS.values()))
    out["jevq"] = {"state": "nova" if ours else "other" if any(links.values()) else "none",
                   "detail": [f"{n} -> {t}" for n, t in links.items() if t]}
    agent = _local_agent_line(paths)
    mine_agent = str(paths.agents / "local_memory_agent.py")
    out["local-agent"] = {"state": "nova" if agent and Path(agent).expanduser() == Path(mine_agent) else
                          "other" if agent else "none", "detail": [agent] if agent else []}
    found = {agent: mcp_state(paths, agent, path) for agent, path in paths.mcp_configs}
    states = set(found.values())
    out["mcp"] = {"state": "nova" if states == {"nova"} else "other" if states & {"other", "unreadable"} else "none",
                  "detail": [f"{agent}: {state}" for agent, state in found.items()]}
    return out


# -- MCP server `nova` ---------------------------------------------------------------------

def mcp_entry(paths: Paths, agent: str) -> dict:
    """The `nova` entry in the agent's own format."""
    server = str(paths.mcp_server)
    if agent == "opencode":
        return {"type": "local", "enabled": True, "command": ["python3", server], "timeout": 15000}
    if agent == "claude":
        return {"type": "stdio", "command": "python3", "args": [server], "env": {}}
    return {"command": "python3", "args": [server]}


_CODEX_HEADER = re.compile(r'^\s*\[\s*mcp_servers\s*\.\s*"?nova"?\s*(\.[^\]]*)?\]')


def _mcp_key(agent: str) -> str:
    return "mcp" if agent == "opencode" else "mcp_servers" if agent == "codex" else "mcpServers"


def _parse(agent: str, text: str) -> dict:
    """The whole config; raises ValueError when it is not plain JSON / TOML or not shaped as expected."""
    if not text.strip():
        return {}
    data = tomllib.loads(text) if agent == "codex" else json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get(_mcp_key(agent), {}), dict):
        raise ValueError("unexpected shape")  # noqa: TRY004  (callers treat ValueError as "unreadable")
    return data


def _mcp_current(agent: str, path: Path) -> dict | None:
    """The `nova` entry as it is now, None when absent. Raises ValueError when the file cannot be read."""
    try:
        data = _parse(agent, _read(path))
    except tomllib.TOMLDecodeError as err:
        raise ValueError(str(err)) from err
    entry = (data.get(_mcp_key(agent)) or {}).get("nova")
    return entry


def _codex_table(paths: Paths) -> str:
    return f'[mcp_servers.nova]\ncommand = "python3"\nargs = [{json.dumps(str(paths.mcp_server))}]\n'


def mcp_state(paths: Paths, agent: str, path: Path) -> str:
    """nova (points at this NOVA), other (a `nova` entry that points elsewhere), none, or unreadable."""
    try:
        current = _mcp_current(agent, path)
    except ValueError:
        return "unreadable"
    if current is None:
        return "none"
    if not isinstance(current, dict):
        return "other"
    command, args = current.get("command"), current.get("args")
    argv = command if isinstance(command, list) else [command, *(args if isinstance(args, list) else [])]
    return "nova" if str(paths.mcp_server) in map(str, argv) else "other"


def _mcp_plan(paths: Paths, remove: bool) -> list[str]:
    if not paths.mcp_configs:
        return ["MCP server nova: no agent found (Claude Code, opencode, Cursor, Codex); nothing to do"]
    lines = []
    for agent, path in paths.mcp_configs:
        state = mcp_state(paths, agent, path)
        if state == "unreadable":
            lines.append(f"{path}: could not read it, left alone; add MCP server nova by hand "
                         f"(python3 {paths.mcp_server})")
        elif remove:
            lines.append(f"{path}: " + ("remove MCP server nova" if state == "nova" else "no NOVA entry, nothing to do"))
        elif state == "other":
            lines.append(f"{path}: has its own MCP server nova, left alone")
        elif state == "nova":
            lines.append(f"{path}: MCP server nova already there")
        else:
            lines.append(f"{path}: add MCP server nova (python3 {paths.mcp_server})"
                         + ("; close running Claude Code sessions first, they rewrite this file" if agent == "claude"
                            else ""))
    return lines


def _codex_edit(text: str, paths: Paths, remove: bool) -> str | None:
    """The new config.toml text, or None when the edit would change anything but NOVA's table."""
    if remove:
        kept, inside = [], False
        for line in text.splitlines(keepends=True):
            if line.lstrip().startswith("["):
                inside = bool(_CODEX_HEADER.match(line))
            if not inside:
                kept.append(line)
        new = "".join(kept).rstrip("\n") + "\n"
    else:
        new = (text.rstrip("\n") + "\n\n" if text.strip() else "") + _codex_table(paths)
    try:
        before, after = tomllib.loads(text), tomllib.loads(new)
    except tomllib.TOMLDecodeError:
        return None
    before.get("mcp_servers", {}).pop("nova", None)
    ours = after.get("mcp_servers", {}).pop("nova", None)
    if (ours is None) != remove:
        return None
    for data in (before, after):
        if data.get("mcp_servers") == {}:
            data.pop("mcp_servers")
    return new if before == after else None


def _mcp_apply(paths: Paths, folder: Path, remove: bool) -> list[str]:
    """Add (or remove) NOVA's entry; returns the files left alone because the edit was not clean."""
    skipped = []
    for agent, link in paths.mcp_configs:
        path = link.resolve()  # a dotfile manager's link: change the file it points at
        state = mcp_state(paths, agent, path)
        if state in ("other", "unreadable") or (state == "nova") != remove:
            continue  # someone else's entry, a file we cannot read, or nothing to change
        text = _read(path)
        if agent == "codex":
            new = _codex_edit(text, paths, remove)
            if new is None:
                skipped.append(str(link))
                continue
        else:
            data = _parse(agent, text)
            servers = data.setdefault(_mcp_key(agent), {})
            if remove:
                servers.pop("nova", None)
            else:
                servers["nova"] = mcp_entry(paths, agent)
            new = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        _backup(paths, folder, path)
        _write(path, new)
    return skipped


# -- changing it ----------------------------------------------------------------------

def _backup(paths: Paths, folder: Path, source: Path) -> None:
    """Copy `source` into the backup folder, keeping its path below the home folder (or its name)."""
    try:
        rel = source.relative_to(Path.home())
    except ValueError:
        rel = Path(source.name)
    dest = folder / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if source.is_symlink():
        dest.with_name(dest.name + ".link").write_text(os.readlink(source) + "\n")
    elif source.is_file():
        shutil.copy2(source, dest)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".nova-tmp")
    tmp.write_text(text, encoding="utf-8")
    if path.exists():
        shutil.copymode(path, tmp)
    os.replace(tmp, path)


def plan(paths: Paths, targets: list[str], remove: bool = False) -> list[str]:
    """What install (or uninstall) would change, in words."""
    lines = []
    if "claude-code" in targets:
        old = _hook_entries(_settings(paths))
        if remove:
            lines.append(f"{paths.claude_settings}: remove NOVA's {sum(1 for _, c in old if str(paths.agents) in c)} hook entries")
        else:
            lines.append(f"{paths.claude_settings}: {len(old)} hook entries replaced by NOVA's {len(HOOKS)} "
                         f"(python3 {paths.agents / 'nova_hooks.py'} <event>); other hooks untouched")
    if "opencode" in targets:
        if remove:
            lines.append(f"remove {_nova_plugin(paths)}")
        else:
            moved = _other_plugins(paths)
            lines.append(f"write {_nova_plugin(paths)}" + (f"; move {', '.join(p.name for p in moved)} into the backup"
                                                          if moved else ""))
    if "jevq" in targets:
        for name, rel in LINKS.items():
            lines.append(f"{paths.bin_dir / name}: " + ("remove the link" if remove else f"link to {paths.agents / rel}"))
    if "local-agent" in targets:
        lines.append(f"{paths.nova_toml}: " + ("remove [runs] local_agent" if remove else
                                               f"[runs] local_agent = {paths.agents / 'local_memory_agent.py'}"))
    if "mcp" in targets:
        lines.extend(_mcp_plan(paths, remove))
    return lines


def apply(paths: Paths, targets: list[str], remove: bool = False) -> Path:
    """Make the changes `plan` lists. Returns the backup folder."""
    folder = paths.backups / time.strftime("agents-%Y%m%d-%H%M%S")
    folder.mkdir(parents=True, exist_ok=True)
    if "claude-code" in targets:
        _backup(paths, folder, paths.claude_settings)
        _write(paths.claude_settings, json.dumps(_with_hooks(_settings(paths), paths, remove), indent=2) + "\n")
    if "opencode" in targets:
        plugin = _nova_plugin(paths)
        _backup(paths, folder, plugin)
        if remove:
            plugin.unlink(missing_ok=True)
            if plugin.parent.is_dir() and not any(plugin.parent.iterdir()):
                plugin.parent.rmdir()
        else:
            for other in _other_plugins(paths):
                _backup(paths, folder, other)
                other.unlink()
            text = (paths.agents / "opencode" / "nova.ts").read_text(encoding="utf-8")
            _write(plugin, text.replace("__NOVA_HOOKS__", str(paths.agents / "nova_hooks.py")))
    if "jevq" in targets:
        paths.bin_dir.mkdir(parents=True, exist_ok=True)
        for name, rel in LINKS.items():
            link = paths.bin_dir / name
            _backup(paths, folder, link)
            if link.exists() or link.is_symlink():
                link.unlink()
            if not remove:
                target = paths.agents / rel
                target.chmod(target.stat().st_mode | 0o111)
                link.symlink_to(target)
    if "local-agent" in targets:
        _backup(paths, folder, paths.nova_toml)
        _write(paths.nova_toml, _with_local_agent(_read(paths.nova_toml), paths, remove))
    if "mcp" in targets:
        for path in _mcp_apply(paths, folder, remove):
            print(f"{path}: left alone, the change would not be clean; edit MCP server nova by hand")
    return folder


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _with_hooks(settings: dict, paths: Paths, remove: bool) -> dict:
    hooks = settings.setdefault("hooks", {})
    first: dict[str, int] = {}
    for event in list(hooks):
        kept = []
        for group in hooks[event]:
            rest = [h for h in group.get("hooks", []) if not _HOOK_COMMAND.search(str(h.get("command", "")))]
            if len(rest) != len(group.get("hooks", [])):
                first.setdefault(event, len(kept))
            if rest:
                kept.append({**group, "hooks": rest})
        hooks[event] = kept
    if not remove:
        for event, matcher, name in reversed(HOOKS):
            group = {"hooks": [{"type": "command", "command": hook_command(paths, name), "timeout": TIMEOUT_S}]}
            if matcher:
                group = {"matcher": matcher, **group}
            hooks.setdefault(event, []).insert(first.get(event, 0), group)
    settings["hooks"] = {event: groups for event, groups in hooks.items() if groups}
    return settings


def _with_local_agent(text: str, paths: Paths, remove: bool) -> str:
    line = f'local_agent = "{paths.agents / "local_memory_agent.py"}"'
    if re.search(r'(?m)^local_agent\s*=.*$', text):
        return re.sub(r'(?m)^local_agent\s*=.*\n?', "" if remove else line + "\n", text, count=1)
    if remove:
        return text
    if re.search(r"(?m)^\[runs\]\s*$", text):
        return re.sub(r"(?m)^\[runs\]\s*$", "[runs]\n" + line, text, count=1)
    return text.rstrip("\n") + "\n\n[runs]\n" + line + "\n"
