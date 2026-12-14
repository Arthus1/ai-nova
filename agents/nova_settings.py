"""Where NOVA's agent hooks, Jev and the local memory agent find NOVA and their settings (standard library only).

Everything comes from NOVA's config ($NOVA_CONFIG, else ~/.config/nova/nova.toml):
  [server]  host, port, data_dir          NOVA's address and data folder
  NOVA's token is <data_dir>/secret (sent as X-Nova-Token; <data_dir>/token-header is the same as a header line for curl -H @file); review signals go to <data_dir>/review-queue.
  [hooks]   brain_gate, skill_gate, brain_dir, repo_names
  [jev]     turn, gate, memory, review, *_daily_max, env_file
A setting is looked up in the process environment first, then nova.toml, then the KEY=value file named by
[jev] env_file (a KEY=value file holding secrets such as TYPESAFE_API_KEY).
"""
from __future__ import annotations

import os
import tomllib
from pathlib import Path

HOME = Path.home()

# nova.toml key -> the name a setting has in the environment or the env file
_KEYS = {
    ("hooks", "brain_gate"): "BRAIN_GATE_MODE",
    ("hooks", "skill_gate"): "NOVA_SKILL_GATE",
    ("hooks", "brain_dir"): "KB_DIR",
    ("jev", "turn"): "JEV_TURN", ("jev", "gate"): "JEV_GATE", ("jev", "memory"): "JEV_MEMORY",
    ("jev", "review"): "JEV_REVIEW", ("jev", "gate_policy"): "JEV_GATE_POLICY",
    ("jev", "turn_daily_max"): "JEV_TURN_DAILY_MAX", ("jev", "gate_daily_max"): "JEV_GATE_DAILY_MAX",
    ("jev", "memory_daily_max"): "JEV_MEMORY_DAILY_MAX", ("jev", "review_daily_max"): "JEV_REVIEW_DAILY_MAX",
}
_BY_NAME = {name: key for key, name in _KEYS.items()}


def _path(value) -> Path:
    return Path(str(value)).expanduser()


def config() -> dict:
    path = _path(os.environ.get("NOVA_CONFIG") or HOME / ".config" / "nova" / "nova.toml")
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _section(name: str) -> dict:
    value = config().get(name)
    return value if isinstance(value, dict) else {}


def data_dir() -> Path:
    if os.environ.get("NOVA_DATA_DIR"):
        return _path(os.environ["NOVA_DATA_DIR"])
    return _path(_section("server").get("data_dir") or HOME / ".local" / "share" / "nova")


def nova_url() -> str:
    if os.environ.get("NOVA_URL"):
        return os.environ["NOVA_URL"].rstrip("/")
    server = _section("server")
    return f"http://{server.get('host', '127.0.0.1')}:{int(server.get('port', 4700))}"


def token_file() -> Path:
    return data_dir() / "secret"


def token_header_file() -> Path:
    """The token as a header line, for `curl -H @file` (NOVA writes it when it starts)."""
    return data_dir() / "token-header"


def token() -> str:
    if os.environ.get("NOVA_TOKEN"):
        return os.environ["NOVA_TOKEN"]
    try:
        return token_file().read_text().strip()
    except OSError:
        return ""


def review_queue() -> Path:
    return data_dir() / "review-queue"


def memory_db() -> Path:
    return _path(os.environ["MEMORY_DB"]) if os.environ.get("MEMORY_DB") else data_dir() / "memory.db"


def nova_db() -> Path:
    return data_dir() / "nova.db"


def env_file() -> Path | None:
    if os.environ.get("NOVA_ENV_FILE"):
        return _path(os.environ["NOVA_ENV_FILE"])
    value = _section("jev").get("env_file")
    return _path(value) if value else None


def _env_values() -> dict[str, str]:
    path = env_file()
    values: dict[str, str] = {}
    if path is None:
        return values
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return values
    for line in lines:
        name, sep, value = line.partition("=")
        if sep and name.strip() and not name.strip().startswith("#"):
            values[name.strip()] = value.strip().strip("'\"")
    return values


def setting(name: str, default: str = "") -> str:
    """The environment, then nova.toml ([hooks] / [jev]), then the env file."""
    if os.environ.get(name):
        return os.environ[name]
    key = _BY_NAME.get(name)
    if key is not None:
        value = _section(key[0]).get(key[1])
        if value is not None and value != "":
            return str(value).lower() if isinstance(value, bool) else str(value)
    return _env_values().get(name) or default


def vault_dir() -> Path | None:
    """NOVA's vault ([vault] dir), for the daily note and as the brain gate's fallback root."""
    value = _section("vault").get("dir")
    return _path(value) if value else None


def brain_dir() -> Path | None:
    """The notes the brain gate asks agents to read ([hooks] brain_dir). None: the brain gate is off."""
    value = setting("KB_DIR")
    return _path(value.rstrip("/")) if value else None


def daily_note() -> Path | None:
    """Today's daily note: <[hooks] daily_notes_dir>/<Month> <N><st|nd|rd|th>, <YYYY>.md, when that folder is set."""
    import datetime
    folder = _section("hooks").get("daily_notes_dir")
    if not folder:
        return None
    today = datetime.date.today()
    day = today.day
    suffix = "th" if 11 <= day % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return _path(folder) / f"{today:%B} {day}{suffix}, {today.year}.md"


def repo_names() -> list[str]:
    """Words that mean a repo is named in a prompt ([hooks] repo_names): this owner's, never a default."""
    value = _section("hooks").get("repo_names")
    return [str(v) for v in value] if isinstance(value, list) else []


def headless() -> bool:
    """A run NOVA started (not the owner's own session)."""
    return bool(os.environ.get("NOVA_RUN_ID"))
