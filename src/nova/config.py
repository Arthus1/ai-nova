"""NOVA settings: built-in defaults, overridden by one TOML file."""

from __future__ import annotations

import os
import re
import tomllib
import shutil
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = Path.home() / ".config" / "nova" / "nova.toml"
OLLAMA_URL = "http://127.0.0.1:11434"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def find_cursor() -> str:
    """Cursor installs both `cursor-agent` and `agent`; prefer the first."""
    return shutil.which("cursor-agent") or shutil.which("agent") or "cursor-agent"


def find_opencode() -> str:
    """The `opencode` on PATH, else where its installer puts it (~/.local/bin/opencode)."""
    return shutil.which("opencode") or str(Path.home() / ".local" / "bin" / "opencode")


PROVIDERS = ("ollama", "claude")
_MODEL_ID = re.compile(r"^[A-Za-z0-9._:/@+-]+$")


def split_brain_id(brain_id: str) -> tuple[str, str]:
    """'ollama:qwen3.5:9b' -> ('ollama', 'qwen3.5:9b'). Raises ValueError for anything odd.

    The model part ends up in a URL body or on a command line, so it is held to a
    strict alphabet and may not look like a flag.
    """
    provider, sep, model = brain_id.partition(":")
    if not sep or provider not in PROVIDERS:
        raise ValueError(f"brain id {brain_id!r} must look like 'ollama:<model>' or 'claude:<model>'")
    if not model or model.startswith("-") or not _MODEL_ID.match(model):
        raise ValueError(f"brain id {brain_id!r} has a model name NOVA will not pass on")
    return provider, model


FREE_MODEL = "opencode/deepseek-v4.1-flash-free"
DEFAULT_CHORES = (
    {"name": "memory-observe", "skill": "memory-observe", "cron": "0 */6 * * *", "model": "local/ollama", "backend": "auto"},
    {"name": "health-check", "skill": "health-check", "cron": "30 9 * * mon", "model": FREE_MODEL, "backend": "auto"},
    {"name": "skill-lifecycle", "skill": "skill-lifecycle", "cron": "0 10 * * mon", "model": FREE_MODEL, "backend": "auto"},
    {"name": "dream", "skill": "dream", "cron": "0 11 1 * *", "model": FREE_MODEL, "backend": "auto"},
)


@dataclass(frozen=True)
class Config:
    host: str = "127.0.0.1"
    port: int = 4700
    data_dir: Path = Path.home() / ".local" / "share" / "nova"
    vault_dir: Path | None = None
    vault_include: tuple[str, ...] = ("AI Brain",)
    # catch-all notes (caches, indexes, logs): searchable, but they never decide what is on topic
    vault_navigation: tuple[str, ...] = ("hot.md", "_index.md", "_topics.md", "log.md")
    # whole: index every note under vault_dir, searchable when the chat's scope is "vault"
    # (the graph and the default chat stay on vault_include); exclude: folders never read at all
    vault_whole: bool = False
    vault_exclude: tuple[str, ...] = ()
    skills_dir: Path = Path.home() / ".claude" / "skills"
    # Claude Code's folder: skills, skills-archive, skills-quarantine, plugins, settings.json
    claude_home: Path = Path.home() / ".claude"
    # a KEY=value file holding secrets such as TYPESAFE_API_KEY, read when it is not in the environment
    env_file: Path | None = None
    # the two endpoints a brain can live on, and the brain NOVA starts with
    ollama_url: str = OLLAMA_URL
    claude_bin: str = "claude"
    claude_models: tuple[str, ...] = ("haiku", "sonnet", "opus", "fable")
    boot_brain: str = "ollama:qwen3.5:9b"
    num_predict: int = 300
    prompt_budget: int = 2500
    top_k: int = 6
    excerpt_chars: int = 700
    history_turns: int = 4
    # where a new visit starts searching: "brain" (AI Brain) or "vault" (every indexed note)
    chat_scope: str = "brain"
    # the nova.toml this process loaded; None when the process was given a Config with no file
    config_path: Path | None = None
    # the LAN listener: HTTPS with NOVA's own CA, a password login for everything (see remote design)
    remote_enabled: bool = False
    remote_bind: str = "0.0.0.0"
    remote_port: int = 4743
    remote_names: tuple[str, ...] = ()
    remote_session_days: int = 30
    # optional modules: Home Assistant (home.py) and NOVA Kitchen, Monsieur Cuisine recipes (kitchen.py)
    home_enabled: bool = True
    kitchen_enabled: bool = True
    kitchen_language: str = "pl-PL"
    kitchen_device: str = "MC3.0"
    # Jev in runs: where a run starts (lanes) and the run supervisor; on | shadow (log only) | off
    jev_lanes: str = "on"
    jev_supervise: str = "on"
    jev_supervise_every_s: int = 300
    jev_lanes_daily_max: int = 200
    jev_supervise_daily_max: int = 300
    # Jev sorts a chat sentence into a command (commands.py); off or unreachable: the local model sorts
    jev_commands: str = "on"
    jev_commands_daily_max: int = 500
    # voice: speech models in a worker process and listening for "hey NOVA" on this machine's microphone, both
    # only while voice is on (one switch; the saved choice in Settings wins over this default)
    voice_enabled: bool = False
    voice_model: str = "small"
    voice_en: str = "en/en_US/lessac/medium/en_US-lessac-medium"
    # hands-free (phase 3): a listening process on this machine's microphone, only while it is switched on
    voice_hands_free: bool = False  # old name: voice is on by default when this or voice_enabled is true
    voice_silence_ms: int = 700     # quiet that ends an utterance
    voice_sensitivity: float = 0.3  # the speech detector's chance a sound needs to count as speech (lower: hears softer)
    voice_finish_ms: int = 900      # then how long NOVA waits for more before acting
    voice_sensitive_by_voice: bool = False  # locks, alarms and the like: changed by a spoken yes, or only from the page
    # player (hands-free phase 2): mpv and yt-dlp, started on the first "play"
    player_enabled: bool = True
    player_volume: int = 70  # 0–100, what mpv starts with
    # questions the chat must keep answering from the right notes: ((question, (vault path, ...), scope), ...)
    known_questions: tuple = ()
    ui_dist: Path = REPO_ROOT / "ui" / "dist"
    # agent runs (Phase 2)
    runs_workspace: Path = Path.home() / "projects"
    # terminals: where a new Claude starts ("ask Claude to … in nova" -> <this>/nova when that folder exists)
    terminal_projects: Path = Path.home() / "projects"
    runs_opencode_bin: str = field(default_factory=lambda: find_opencode())
    runs_opencode_explicit: bool = False  # [runs] opencode_bin is set in nova.toml
    runs_opencode_model: str = "opencode/deepseek-v4.1-flash-free"
    runs_claude_model: str = "haiku"
    runs_pin: str | None = None  # [runs] pin: every run goes to this backend, no auto, no fallback
    cursor_bin: str = field(default_factory=lambda: find_cursor())
    cursor_explicit: bool = False  # [cursor] bin is set in nova.toml
    cursor_models: tuple[str, ...] = ("auto",)
    codex_bin: str = field(default_factory=lambda: shutil.which("codex") or "codex")
    codex_explicit: bool = False  # [codex] bin is set in nova.toml
    codex_models: tuple[str, ...] = ()  # empty: Codex picks its own default
    runs_max_parallel: int = 2
    runs_timeout_minutes: int = 30  # without any step, the agent's or a sub-agent's
    runs_max_minutes: int = 180  # the longest a run may take, however busy
    runs_loop_repeat: int = 3  # [runs] loop_repeat: same call this many times in a row is a loop (0 = off)
    # memory (Phase 3)
    memory_budget_chars: int = 600000
    # Claude Code transcripts, for spend and tokens on the Overview
    claude_projects: Path = Path.home() / ".claude" / "projects"
    # scheduled chores (Phase 4a): name -> {cron, skill, model, backend}
    schedule_overrides: tuple = ()
    # the program for `local/ollama` runs (the local memory pass); none: those runs fail with a clear error
    runs_local_agent: str | None = None
    # Connections: the Headroom proxy's health URL; unset (the default) means it is not listed or probed
    connections_headroom_url: str | None = None

    @property
    def token_path(self) -> Path:
        return self.data_dir / "secret"

    @property
    def token_header_path(self) -> Path:
        """The token as a ready header line, for `curl -H @file` (keeps the token off command lines)."""
        return self.data_dir / "token-header"

    @property
    def auth_headers(self) -> tuple[str, ...]:
        return ("X-Nova-Token",)

    @property
    def review_queue_dir(self) -> Path:
        return self.data_dir / "review-queue"

    @property
    def jev_dirs(self) -> tuple[Path, ...]:
        return (self.data_dir / "jev",)

    @property
    def limit_markers(self) -> tuple[Path, ...]:
        return (self.data_dir / "claude-limit-until",)

    def in_brain(self, path: str | None) -> bool:
        """Is this vault-relative note path in the AI Brain part of the vault (vault_include)?"""
        return bool(path) and any(path == f or path.startswith(f.rstrip("/") + "/") for f in self.vault_include)

    @property
    def kitchen_dir(self) -> Path:
        return self.data_dir / "kitchen"

    @property
    def voice_dir(self) -> Path:
        return self.data_dir / "voice"

    @property
    def player_dir(self) -> Path:
        return self.data_dir / "player"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "nova.db"

    @property
    def runs_dir(self) -> Path:
        return self.data_dir / "runs"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def chores(self) -> list[dict]:
        """The scheduled chores: the built-in ones, plus or changed by [schedules.<name>]."""
        merged = {c["name"]: dict(c) for c in DEFAULT_CHORES}
        for name, values in self.schedule_overrides:
            merged[name] = {**merged.get(name, {"name": name, "skill": name, "backend": "auto"}), **dict(values)}
        return list(merged.values())

    @property
    def memory_db(self) -> Path:
        return self.data_dir / "memory.db"

    # Home: NOVA's Home Assistant and Tuya settings
    @property
    def home_config_file(self) -> Path:
        return self.data_dir / "home-assistant.json"

    @property
    def tuya_config_file(self) -> Path:
        return self.data_dir / "tuya-cloud.json"


def _path(value: str) -> Path:
    return Path(value).expanduser()


PINNABLE = ("claude", "opencode", "cursor", "codex")


# nova.toml keys that no longer exist; a file that still has one is refused, not silently ignored
REMOVED_KEYS = (
    ("memory", "history_db"),
    ("auth", "token_file"),
    ("auth", "token_headers"),
    ("review", "queue_dir"),
    ("jev", "log_dirs"),
    ("runs", "limit_files"),
    ("runs", "env"),
)


def load_config(path: Path | None = None) -> Config:
    """Read settings from `path`, else $NOVA_CONFIG, else ~/.config/nova/nova.toml.

    A missing file means built-in defaults.
    """
    if path is None:
        path = Path(os.environ.get("NOVA_CONFIG") or DEFAULT_CONFIG_PATH)
    raw: dict = {}
    if path.is_file():
        with path.open("rb") as fh:
            raw = tomllib.load(fh)
    for section, key in REMOVED_KEYS:
        if isinstance(raw.get(section), dict) and key in raw[section]:
            raise ValueError(f"{section}.{key} was removed (2026-11-30): delete it from nova.toml")

    server = raw.get("server", {})
    vault = raw.get("vault", {})
    memory = raw.get("memory", {})
    chat = raw.get("chat", {})
    values: dict = {}

    if "host" in server:
        values["host"] = server["host"]
    if "port" in server:
        values["port"] = int(server["port"])
    if "data_dir" in server:
        values["data_dir"] = _path(server["data_dir"])
    if "ui_dist" in server:
        values["ui_dist"] = _path(server["ui_dist"])
    if "dir" in vault:
        values["vault_dir"] = _path(vault["dir"])
    if "include" in vault:
        values["vault_include"] = tuple(vault["include"])
    if "navigation" in vault:
        values["vault_navigation"] = tuple(vault["navigation"])
    if "whole" in vault:
        values["vault_whole"] = bool(vault["whole"])
    if "exclude" in vault:
        values["vault_exclude"] = tuple(str(f).strip("/") for f in vault["exclude"])
    if "skills_dir" in memory:
        values["skills_dir"] = _path(memory["skills_dir"])
    if "budget_chars" in memory:
        values["memory_budget_chars"] = int(memory["budget_chars"])
    for key in ("prompt_budget", "top_k", "excerpt_chars", "history_turns"):
        if key in chat:
            values[key] = int(chat[key])
    if "scope" in chat:
        scope = str(chat["scope"])
        if scope not in ("brain", "vault"):
            raise ValueError(f'chat.scope must be "brain" or "vault", got {chat["scope"]!r}')
        values["chat_scope"] = scope
    values["config_path"] = path

    values["known_questions"] = tuple(
        (str(entry["ask"]), tuple(str(n) for n in entry.get("notes", ())), str(entry.get("scope", "brain")))
        for entry in raw.get("known_question", []) if isinstance(entry, dict) and entry.get("ask"))

    for question in values["known_questions"]:
        if question[2] not in ("brain", "vault"):
            raise ValueError(f'known_question "{question[0]}": scope must be "brain" or "vault"')

    remote = raw.get("remote", {})
    if "enabled" in remote:
        values["remote_enabled"] = bool(remote["enabled"])
    if "bind" in remote:
        values["remote_bind"] = str(remote["bind"])
    if "port" in remote:
        values["remote_port"] = int(remote["port"])
    if "names" in remote:
        values["remote_names"] = tuple(str(n) for n in remote["names"])
    if "session_days" in remote:
        values["remote_session_days"] = int(remote["session_days"])
    home_cfg = raw.get("home", {})
    if "enabled" in home_cfg:
        values["home_enabled"] = bool(home_cfg["enabled"])
    kitchen = raw.get("kitchen", {})
    if "enabled" in kitchen:
        values["kitchen_enabled"] = bool(kitchen["enabled"])
    if "language" in kitchen:
        values["kitchen_language"] = str(kitchen["language"])
    if "device" in kitchen:
        values["kitchen_device"] = str(kitchen["device"])

    jev_cfg = raw.get("jev", {})
    if "env_file" in jev_cfg:
        values["env_file"] = _path(jev_cfg["env_file"])
    for key in ("lanes", "supervise", "commands"):
        if key in jev_cfg:
            value = str(jev_cfg[key]).lower()
            if value not in ("on", "shadow", "off"):
                raise ValueError(f'jev.{key} must be "on", "shadow" or "off", got {jev_cfg[key]!r}')
            values[f"jev_{key}"] = value
    for key in ("supervise_every_s", "lanes_daily_max", "supervise_daily_max", "commands_daily_max"):
        if key in jev_cfg:
            values[f"jev_{key}"] = int(jev_cfg[key])

    voice_cfg = raw.get("voice", {})
    if "enabled" in voice_cfg:
        values["voice_enabled"] = bool(voice_cfg["enabled"])
    for key in ("model", "en"):  # an old [voice] pl is ignored: NOVA speaks English only
        if key in voice_cfg:
            values[f"voice_{key}"] = str(voice_cfg[key])
    for key in ("hands_free", "sensitive_by_voice"):
        if key in voice_cfg:
            values[f"voice_{key}"] = bool(voice_cfg[key])
    for key in ("silence_ms", "finish_ms"):
        if key in voice_cfg:
            values[f"voice_{key}"] = int(voice_cfg[key])
            if values[f"voice_{key}"] <= 0:
                raise ValueError(f"voice.{key} must be more than 0, got {voice_cfg[key]!r}")
    if "sensitivity" in voice_cfg:
        value = voice_cfg["sensitivity"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.2 <= value <= 0.9:  # below 0.2 the bar inside an utterance (minus listenworker.STAY) nears 0 and silence never ends it
            raise ValueError(f"voice.sensitivity must be a number from 0.2 to 0.9, got {value!r}")
        values["voice_sensitivity"] = float(value)

    player_cfg = raw.get("player", {})
    if "enabled" in player_cfg:
        values["player_enabled"] = bool(player_cfg["enabled"])
    if "volume" in player_cfg:
        values["player_volume"] = int(player_cfg["volume"])
        if not 0 <= values["player_volume"] <= 100:
            raise ValueError(f"player.volume must be 0 to 100, got {player_cfg['volume']!r}")

    terminal_cfg = raw.get("terminal", {})
    if "projects" in terminal_cfg:
        values["terminal_projects"] = _path(terminal_cfg["projects"])
        if not values["terminal_projects"].is_absolute():
            raise ValueError(f"terminal.projects must be an absolute path (or start with ~), got {terminal_cfg['projects']!r}")

    run_cfg = raw.get("runs", {})
    if "workspace" in run_cfg:
        values["runs_workspace"] = _path(run_cfg["workspace"])
    if "opencode_bin" in run_cfg:
        values["runs_opencode_bin"] = str(_path(run_cfg["opencode_bin"]))
        values["runs_opencode_explicit"] = True
    for key in ("opencode_model", "claude_model"):
        if key in run_cfg:
            values[f"runs_{key}"] = str(run_cfg[key])
    for key in ("max_parallel", "timeout_minutes", "max_minutes"):
        if key in run_cfg:
            values[f"runs_{key}"] = int(run_cfg[key])

    if "loop_repeat" in run_cfg:
        repeat = run_cfg["loop_repeat"]
        if isinstance(repeat, bool) or not isinstance(repeat, int) or repeat == 1 or repeat < 0:
            raise ValueError(f"runs.loop_repeat must be 0 (off) or at least 2, got {repeat!r}")
        values["runs_loop_repeat"] = repeat
    if "pin" in run_cfg:
        if run_cfg["pin"] not in PINNABLE:
            raise ValueError(f"runs.pin names {run_cfg['pin']!r}, but it must be one of {', '.join(PINNABLE)}")
        values["runs_pin"] = run_cfg["pin"]
    for name in ("cursor", "codex"):
        section = raw.get(name, {})
        if "bin" in section:
            values[f"{name}_bin"] = str(_path(section["bin"]))
            values[f"{name}_explicit"] = True
        if "models" in section:
            values[f"{name}_models"] = tuple(str(m) for m in section["models"])

    if "local_agent" in run_cfg:
        values["runs_local_agent"] = str(_path(run_cfg["local_agent"]))
    values["schedule_overrides"] = tuple(
        (name, tuple((k, str(v)) for k, v in entry.items() if k in ("cron", "skill", "model", "backend")))
        for name, entry in raw.get("schedules", {}).items() if isinstance(entry, dict))

    if "headroom_url" in raw.get("connections", {}):
        values["connections_headroom_url"] = str(raw["connections"]["headroom_url"])

    ollama = raw.get("ollama", {})
    claude = raw.get("claude", {})
    brain = raw.get("brain", {})
    if "url" in ollama:
        values["ollama_url"] = str(ollama["url"]).rstrip("/")
    if "bin" in claude:
        values["claude_bin"] = str(_path(claude["bin"]))
    if "models" in claude:
        values["claude_models"] = tuple(claude["models"])
    if "boot" in brain:
        values["boot_brain"] = brain["boot"]
    if "num_predict" in brain:
        values["num_predict"] = int(brain["num_predict"])

    cfg = Config(**values)
    if cfg.host not in LOOPBACK_HOSTS:
        raise ValueError(
            f"server.host must be a loopback address in Phase 1, got {cfg.host!r}"
        )
    if cfg.remote_enabled and cfg.remote_port == cfg.port:
        raise ValueError(f"remote.port must differ from server.port ({cfg.port})")
    try:
        provider, model = split_brain_id(cfg.boot_brain)
    except ValueError as exc:
        raise ValueError(f"brain.boot: {exc}") from None
    if provider == "claude" and model not in cfg.claude_models:
        raise ValueError(
            f"brain.boot names {cfg.boot_brain!r}, but the claude models are "
            f"{', '.join(cfg.claude_models)}"
        )
    return cfg


def _section_name(line: str) -> str | None:
    """The name of a `[table]` or `[[array]]` header, or None for an ordinary line."""
    stripped = line.strip()
    if not stripped.startswith("[") or not stripped.endswith("]"):
        return None
    return stripped.strip("[]").strip()


def write_chat_scope(path: Path, scope: str) -> None:
    """Set `[chat] scope` in an existing nova.toml and leave every other line alone."""
    if scope not in ("brain", "vault"):
        raise ValueError(f'chat.scope must be "brain" or "vault", got {scope!r}')
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    chat_start = None
    chat_end = len(lines)
    for index, line in enumerate(lines):
        name = _section_name(line)
        if name is None:
            continue
        if name == "chat" and chat_start is None:
            chat_start = index
        elif chat_start is not None:
            chat_end = index
            break
    new_line = f'scope = "{scope}"'
    if chat_start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend(["[chat]", new_line])
    else:
        replaced = False
        for index in range(chat_start + 1, chat_end):
            stripped = lines[index].strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.split("=", 1)[0].strip() == "scope":
                lines[index] = new_line
                replaced = True
                break
        if not replaced:
            lines.insert(chat_start + 1, new_line)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_vault_whole(path: Path, enabled: bool) -> None:
    """Set `[vault] whole` and leave every other line alone."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    start = None
    end = len(lines)
    for index, line in enumerate(lines):
        name = _section_name(line)
        if name is None:
            continue
        if name == "vault" and start is None:
            start = index
        elif start is not None:
            end = index
            break
    new_line = "whole = true" if enabled else "whole = false"
    if start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend(["[vault]", new_line])
    else:
        replaced = False
        for index in range(start + 1, end):
            stripped = lines[index].strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.split("=", 1)[0].strip() == "whole":
                lines[index] = new_line
                replaced = True
                break
        if not replaced:
            lines.insert(start + 1, new_line)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
