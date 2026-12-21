"""Which agent CLI runs a run, and exactly how it is started.

Port of pick_backend / build_agent_argv / the environment set-up in agent-runner.sh.
The prompt always goes on stdin, never on the command line.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from collections.abc import Callable
from pathlib import Path

import httpx

from . import uploads
from .config import Config
from .runs import Run

_MODEL = re.compile(r"^[A-Za-z0-9._:/@+-]+$")
_CLAUDE_MODEL = re.compile(r"^(haiku|sonnet|opus|fable|claude-)", re.IGNORECASE)
# what Claude Code prints when its usage limit is reached
_LIMIT = re.compile(r"hit your [\w -]*limit|usage limit reached|limit reached\|\d{9,}|rate_limit_error.*?usage",
                    re.IGNORECASE)
# what Cursor and Codex print when nobody is logged in
_AUTH = {
    "claude": re.compile(r"not logged in|please run /login|invalid api key", re.IGNORECASE),
    "cursor": re.compile(r"authentication required|not logged in|agent login|cursor-agent login|login required"
                         r"|unauthorized|CURSOR_API_KEY", re.IGNORECASE),
    "codex": re.compile(r"not logged in|codex login|OPENAI_API_KEY|401 unauthorized|missing bearer"
                        r"|incorrect api key|invalid api key|authentication required", re.IGNORECASE),
}
_AUTH_MESSAGE = {
    "claude": "Claude Code is not logged in: run `claude` once to log in (or set ANTHROPIC_API_KEY), then run this again.",
    "cursor": "Cursor is not logged in: run `cursor-agent login` (or set CURSOR_API_KEY), then run this again.",
    "codex": "Codex is not logged in: run `codex login` (or set OPENAI_API_KEY), then run this again.",
}
CHOICES = ("auto", "claude", "opencode", "ollama", "cursor", "codex")
FALLBACK_CLAUDE_MODEL = "haiku"
# Claude Code must talk to Anthropic with the subscription login unless NOVA says otherwise
CLAUDE_ENV_DROP = ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
# secrets only Claude Code (the subscription) or NOVA's own hooks (Jev) use: no other agent CLI gets them
OTHER_AGENT_ENV_DROP = ("CLAUDE_CODE_OAUTH_TOKEN", "TYPESAFE_API_KEY")
_SESSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
_PROVIDER_MODEL = re.compile(r"^[\w.-]+/[\w.:/@+-]+$")


class RunRefused(ValueError):
    """The run cannot be started as asked. The message is shown to the owner."""


def valid_model(model: str | None) -> bool:
    return bool(model) and bool(_MODEL.match(model)) and not model.startswith("-") and "/-" not in model


def usage_limit(text: str) -> bool:
    return bool(text) and bool(_LIMIT.search(text))


def auth_error(backend: str, text: str) -> str | None:
    """The owner-facing message when Cursor or Codex failed because nobody is logged in."""
    found = _AUTH.get(backend)
    return _AUTH_MESSAGE[backend] if found and text and found.search(text) else None


def check_pin(cfg: Config, backend: str | None) -> None:
    """With `[runs] pin` set, only `auto` or the pinned backend may be asked for."""
    if cfg.runs_pin and backend not in (None, "auto", cfg.runs_pin):
        raise RunRefused(f"this machine runs every agent on {cfg.runs_pin}")


def valid_session(session_id: str | None) -> bool:
    """A session id is passed to an agent CLI only when it cannot be read as a flag or path."""
    return bool(session_id) and bool(_SESSION.match(session_id))


def listed_model(line: str) -> bool:
    """A line of `opencode models` that is a provider/model name (not a path, a URL or log noise)."""
    return valid_model(line) and bool(_PROVIDER_MODEL.match(line)) and "://" not in line


def resume_id(run: Run, backend: str) -> tuple[str | None, str | None]:
    """(the session id to resume, or None) and, when the run had one it cannot use, why not."""
    sid = run.session_id
    if not sid:
        return None, None
    if not valid_session(sid):
        return None, "its session id is not one NOVA will pass on"
    owner = run.backend_choice
    if owner == "auto":
        owner = "opencode" if sid.startswith("ses_") else "claude"
    if owner != backend and not {owner, backend} <= {"claude", "ollama"}:
        return None, f"that session belongs to {owner}, not {backend}"
    if backend in ("claude", "ollama") and sid.startswith("ses_"):
        return None, "that is an opencode session"
    if backend == "opencode" and not sid.startswith("ses_"):
        return None, "that is not an opencode session"
    if backend == "codex" and run.mode == "ask":
        return None, "a Codex session cannot be resumed read-only"
    return sid, None


def _claude_session(session_id: str | None) -> bool:
    return bool(session_id) and not session_id.startswith("ses_")


def pick_backend(run: Run, cfg: Config) -> str:
    if run.model_choice and run.model_choice.startswith("local/"):
        return "local"  # the memory pass: a script against local Ollama, not an agent CLI
    if cfg.runs_pin:
        return cfg.runs_pin
    if run.backend_choice in ("claude", "opencode", "ollama", "cursor", "codex"):
        return run.backend_choice
    if run.model_choice and _CLAUDE_MODEL.match(run.model_choice):
        return "claude"
    if _claude_session(run.session_id):
        return "claude"  # only Claude can continue a Claude session
    return "opencode" if os.access(cfg.runs_opencode_bin, os.X_OK) else "claude"


def build_prompt(run: Run) -> str:
    names = [s for s in (run.skill or "").split(",") if s]
    if len(names) > 1:
        listed = ", then ".join(f"`{n}`" for n in names)
        prompt = f"Use these skills, in this order: {listed}.\n\n{run.prompt}"
    else:
        prompt = f"Use the `{names[0]}` skill.\n\n{run.prompt}" if names else run.prompt
    files = uploads.prompt_block(run.attachment_list())
    return f"{prompt}\n\n{files}" if files else prompt


def model_for(run: Run, backend: str, cfg: Config) -> str:
    model = run.model_choice
    if backend == "claude":
        return model if model and _CLAUDE_MODEL.match(model) else cfg.runs_claude_model
    if backend == "local":
        return model or "local/ollama"
    if backend == "ollama":
        if model:
            return model.removeprefix("ollama/")
        provider, _, boot_model = cfg.boot_brain.partition(":")
        if provider == "llamacpp":
            return f"llamacpp/{boot_model}"
        return boot_model if provider == "ollama" else ""
    if backend in ("cursor", "codex"):
        # a model another backend's list named (the chores carry opencode's free one) is not theirs
        own = model if model and not model.startswith("opencode/") and not _CLAUDE_MODEL.match(model) else ""
        return own or ("auto" if backend == "cursor" else "")
    # opencode: an explicit non-Claude model (opencode/…, ollama/…, llamacpp/…) wins
    if model and "/" in model and not _CLAUDE_MODEL.match(model):
        return model
    return cfg.runs_opencode_model


def default_ollama_ctx(cfg: Config) -> Callable[[str], int | None]:
    def fetch(model: str) -> int | None:
        try:
            response = httpx.post(f"{cfg.ollama_url}/api/show", json={"model": model}, timeout=5,
                                  trust_env=False)
            match = re.search(r"num_ctx\s+(\d+)", response.json().get("parameters") or "")
            return int(match.group(1)) if match else None
        except (httpx.HTTPError, ValueError):
            return None
    return fetch


def default_llamacpp_ctx(cfg: Config) -> Callable[[], int | None]:
    def fetch() -> int | None:
        try:
            response = httpx.get(f"{cfg.llamacpp_url}/props", timeout=5, trust_env=False)
            return int(response.json()["default_generation_settings"]["n_ctx"]) or None
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return None
    return fetch


def declared_window(env: dict[str, str]) -> int | None:
    """The context window NOVA told opencode a local model has (see `agent_command`); None for any other run."""
    try:
        providers = json.loads(env.get("OPENCODE_CONFIG_CONTENT") or "{}").get("provider") or {}
        return next(model["limit"]["context"] for p in providers.values() for model in p["models"].values())
    except (ValueError, KeyError, TypeError, AttributeError, StopIteration):
        return None


def agent_command(run: Run, backend: str, cfg: Config, run_dir: Path,
                  ollama_ctx: Callable[[str], int | None] | None = None,
                  llamacpp_ctx: Callable[[], int | None] | None = None) -> tuple[list[str], dict[str, str]]:
    if run.model_choice is not None and not valid_model(run.model_choice):
        raise RunRefused(f"{run.model_choice!r} is not a model name NOVA will pass on.")
    model = model_for(run, backend, cfg)
    if not valid_model(model) and not (backend == "codex" and model == ""):  # "": Codex's own default
        raise RunRefused(f"{model!r} is not a model name NOVA will pass on.")
    env = {k: v for k, v in os.environ.items() if k not in CLAUDE_ENV_DROP}
    if backend in ("opencode", "cursor", "codex"):
        for key in OTHER_AGENT_ENV_DROP:
            env.pop(key, None)
    session, _ = resume_id(run, backend)
    nova = f"http://127.0.0.1:{cfg.port}"
    env.update({"NOVA_RUN_ID": run.id, "NOVA_URL": nova, "PROMPT_FILE": str(run_dir / "prompt")})

    if backend == "local":
        if not cfg.runs_local_agent:
            raise RunRefused("No local agent is set up: set [runs] local_agent in nova.toml.")
        env.update({"MEMORY_URL": nova, "MEMORY_DB": str(cfg.memory_db)})
        provider, _, boot_model = cfg.boot_brain.partition(":")
        if provider == "llamacpp" and cfg.llamacpp_url:  # the memory pass uses the boot brain's server
            env.update({"LLAMACPP_URL": cfg.llamacpp_url, "LOCAL_MEMORY_MODEL": boot_model})
        return [cfg.runs_local_agent], env

    if backend == "opencode":
        # without --print-logs opencode keeps its errors to its own log file: on the free usage limit
        # it then hangs with no output at all, and the runner could not tell (see runner._attempt).
        # opencode 2 prints its server's logs only with --standalone, which also gives each run a private
        # server that reads this run's environment and OPENCODE_CONFIG_CONTENT (not the shared background one)
        argv = [cfg.runs_opencode_bin, "run", "--standalone", "--format", "json", "--print-logs",
                "--log-level", "error",
                "-m", model]
        argv += ["--agent", "plan"] if run.mode == "ask" else ["--auto"]
        if session:
            argv += ["--session", session]
        # a headless run has nobody to answer opencode's question tool: it cancels the question and the
        # agent guesses, so the tool is denied and the prompt tells the agent to ask in its final message
        config: dict = {"permission": {"question": "deny"}}
        if model.startswith("ollama/"):
            name = model.removeprefix("ollama/")
            ctx = (ollama_ctx or default_ollama_ctx(cfg))(name) or 4096
            # Ollama's /v1 ignores per-request num_ctx: declare the real window so opencode
            # compacts before Ollama silently truncates; slim mode keeps the prompt small
            config["provider"] = {"ollama": {"models": {name: {
                "name": name, "limit": {"context": ctx, "output": min(ctx // 4, 4096)}}}}}
            env["OPENCODE_DISABLE_CLAUDE_CODE_SKILLS"] = "1"
            env["OPENCODE_DISABLE_EXTERNAL_SKILLS"] = "1"
        elif model.startswith("llamacpp/"):
            if not cfg.llamacpp_url:
                raise RunRefused("No llama.cpp server is set up: set [llamacpp] url in nova.toml.")
            name = model.removeprefix("llamacpp/")
            # opencode does not know this server: name it, with the window the server was started with
            ctx = (llamacpp_ctx or default_llamacpp_ctx(cfg))() or 4096
            config["provider"] = {"llamacpp": {
                "npm": "@ai-sdk/openai-compatible", "name": "llama.cpp",
                "options": {"baseURL": f"{cfg.llamacpp_url}/v1", "apiKey": "none"},
                "models": {name: {"name": name, "tool_call": True,
                                  "limit": {"context": ctx, "output": min(ctx // 4, 4096)}}}}}
            env["OPENCODE_DISABLE_CLAUDE_CODE_SKILLS"] = "1"
            env["OPENCODE_DISABLE_EXTERNAL_SKILLS"] = "1"
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps(config)
        return argv, env

    if backend == "cursor":
        argv = [cfg.cursor_bin, "-p", "--output-format", "stream-json", "--stream-partial-output", "--trust",
                "--model", model]
        argv += ["--mode", "ask"] if run.mode == "ask" else ["--force"]
        if session:
            argv += ["--resume", session]
        return argv, env

    if backend == "codex":
        argv = [cfg.codex_bin, "exec", "--json", "--skip-git-repo-check"]
        if model:
            argv += ["-m", model]
        argv += ["--sandbox", "read-only" if run.mode == "ask" else "workspace-write"]
        if session:
            argv += ["resume", session]
        return argv + ["-"], env

    argv = [cfg.claude_bin, "-p", "--output-format", "stream-json", "--verbose",
            "--include-partial-messages", "--model", model.removeprefix("llamacpp/"),
            "--permission-mode", "plan" if run.mode == "ask" else "bypassPermissions"]
    if backend == "claude" and model != FALLBACK_CLAUDE_MODEL:
        argv += ["--fallback-model", FALLBACK_CLAUDE_MODEL]
    if session:
        argv += ["--resume", session]
        if valid_session(run.resume_at):  # going back: the session as it was after that answer, as a new one
            argv += ["--resume-session-at", run.resume_at, "--fork-session"]
    # by itself Claude Code stops sub-agents still working 10 min after the main agent's last turn, and the run
    # then looks finished: the runner's own limits decide instead
    env["CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"] = "0"
    if backend == "ollama":
        env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)  # the subscription token must not reach the local server
        if model.startswith("llamacpp/"):
            if not cfg.llamacpp_url:
                raise RunRefused("No llama.cpp server is set up: set [llamacpp] url in nova.toml.")
            # Qwen4's chat template rejects the tool_reference parts Claude Code sends with tool search
            env.update({"ANTHROPIC_BASE_URL": cfg.llamacpp_url, "ANTHROPIC_AUTH_TOKEN": "llamacpp",
                        "ANTHROPIC_API_KEY": "", "ENABLE_TOOL_SEARCH": "false"})
        else:
            env.update({"ANTHROPIC_BASE_URL": cfg.ollama_url, "ANTHROPIC_AUTH_TOKEN": "ollama",
                        "ANTHROPIC_API_KEY": ""})
    return argv, env


def terminal_command(run: Run, cfg: Config) -> str | None:
    """The shell line that continues this run's agent session in a terminal, or None when there is none
    (no session, a local or Ollama run, or a folder that is gone: the agents keep sessions per folder)."""
    backend = run.backend
    if not valid_session(run.session_id) or backend not in ("claude", "opencode", "cursor", "codex"):
        return None
    if backend == "opencode" and not run.session_id.startswith("ses_"):
        return None
    if run.workspace:
        folder = Path(run.workspace)
        if not folder.is_dir():
            return None
    else:
        folder = cfg.runs_workspace if cfg.runs_workspace and Path(cfg.runs_workspace).is_dir() else Path.home()
    sid = run.session_id
    argv = {"claude": [cfg.claude_bin, "--resume", sid], "opencode": [cfg.runs_opencode_bin, "--session", sid],
            "cursor": [cfg.cursor_bin, "--resume", sid], "codex": [cfg.codex_bin, "resume", sid]}[backend]
    return f"cd {shlex.quote(str(folder))} && {shlex.join(argv)}"
