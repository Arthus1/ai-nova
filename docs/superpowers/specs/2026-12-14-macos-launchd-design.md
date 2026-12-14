# AI Nova on Travis's Mac

Nova runs beside the Agentic OS Dashboard. Nova serves its own page and its own agent runner. The dashboard container, its LaunchAgent, and its Cursor queue stay as they are.

Date: 2026-12-14.

## Goal

On this Mac, Nova is available at http://127.0.0.1:4700 after login. A new run can use any model OpenCode lists through the existing EnMaas config, or the Cursor agent, chosen on that run. The default when a run is left on Automatic is an EnMaas model. The dashboard stays at http://127.0.0.1:3888.

## What runs where

| Process | LaunchAgent | Command |
|---|---|---|
| Nova page | `com.nova.serve` | `uv run --project <repo> nova serve` |
| Nova runner | `com.nova.runner` | `uv run --project <repo> nova runner` |
| Dashboard page | `com.agentic-os.dashboard` | existing Podman container on port 3888 |
| Dashboard runner | `com.agentic-os.agent-runner` | existing `agent-runner.sh` |
| Ollama | existing Podman container | `http://127.0.0.1:11434` |
| Notes | none | Obsidian vault, read by Nova |

`<repo>` is `/Users/travis/Github/ai-nova`. The wrappers resolve it from their own path (`scripts/` → repo root), so the plists do not hardcode it.

OpenCode is `/opt/homebrew/bin/opencode`, using `~/.config/opencode/opencode.json`. That file already points the providers at `https://api.enmaas.devshift.net/v1`. On this machine `opencode models` lists 125 models, including the `enmaas/…` ids.

Cursor is `/Users/travis/.local/bin/agent`, the same CLI the dashboard runner uses.

A run is stored in `~/.local/share/nova/runs.db`. The Nova runner starts the CLI. OpenCode is invoked as `opencode run --standalone -m <model>`. That private server reads the runner process environment. It does not read the background `opencode service` environment. Cursor is invoked as `agent -p`. Ask mode stays read-only (`--agent plan` for OpenCode, `--mode ask` for Cursor). There is no `[runs] pin`.

Both queues are independent. Two runs aimed at the same folder can edit it at the same time. The default workspace is an empty directory Nova owns, so a run that does not name a folder, including preflight's checks, does not land in a git checkout. A real task picks its folder in the New Run form.

## Machine config

`~/.config/nova/nova.toml` is created only when that file is absent. A later install never overwrites it. The file is not committed. It contains:

```toml
[server]
host = "127.0.0.1"
port = 4700

[vault]
dir = "/Users/travis/Documents/MBP-M3-RH/Obsidian-Work-Vault/Obsidian-Work"
include = ["AI Brain"]

[ollama]
url = "http://127.0.0.1:11434"

[brain]
boot = "ollama:qwen3.5:9b"

[runs]
workspace = "~/.local/share/nova/workspace"
opencode_bin = "/opt/homebrew/bin/opencode"
opencode_model = "enmaas/rits/zai-org/glm-5-3"

[cursor]
bin = "/Users/travis/.local/bin/agent"

[home]
enabled = false

[kitchen]
enabled = false

[player]
enabled = false

[jev]
lanes = "off"
supervise = "off"
commands = "off"
```

Nova's notes brain is `ollama:qwen3.5:9b`, the model Nova was tested with. The configure script pulls it into the existing Podman Ollama when `ollama list` does not already show it. `qwen3:14b` (9.3 GB) and `nomic-embed-text` stay installed. Open Brain keeps using them. The script never runs `ollama rm`. If Ollama is not answering at `http://127.0.0.1:11434`, the script exits 1 and does not install the LaunchAgents.

Home, Kitchen, and the player default to on inside Nova. Left that way, Kitchen preflight calls Lidl and fails, and the player preflight fails when `mpv` is missing. This setup turns all three off. Voice already defaults to off.

Jev's three switches stay `off`. This Mac has no `TYPESAFE_API_KEY`. With the switches on and no key, Nova would not call TypeSafe, and preflight would warn instead of passing. `lanes` stays off even after a key is added: with a key, a hard Automatic run that names no model starts on Claude Sonnet or Opus. A run that picks OpenCode, Cursor, or a model is unaffected. Turning `commands` or `supervise` on later is a separate change and needs the key in `~/.config/nova/nova.env` (mode `600`) plus `env_file` under `[jev]`.

The EnMaas key is not written into `nova.toml`, the plists, the repo, or a log line.

## LaunchAgents

Two plists in `~/Library/LaunchAgents`:

- `com.nova.serve.plist`
- `com.nova.runner.plist`

Each one:

- `RunAtLoad` true, `KeepAlive` true, `ThrottleInterval` 10
- `ProgramArguments`: `/bin/bash`, `-lc`, `exec <wrapper>`
- `EnvironmentVariables`: `HOME` set to the user home
- stdout and stderr to `~/Library/Logs/nova-serve.log` or `~/Library/Logs/nova-runner.log`

The serve wrapper sets `PATH` to include `$HOME/.local/bin`, `/opt/homebrew/bin`, `/usr/local/bin`, and the system directories, then `exec`s `uv run --project <repo> nova serve`. It does not need the EnMaas key.

The runner wrapper does the same `PATH` setup, then:

1. Reads `~/.cursor/agentic-os.env` when that file exists and exports only `ENMAAS_API_KEY` and `CURSOR_API_KEY`. A value may be wrapped in double quotes; the quotes are removed. The rest of the file is not exported and the file is not executed.
2. If `ENMAAS_API_KEY` is still empty and `/Users/travis/enmaas_key` exists: if that file is mode `600`, export its contents as `ENMAAS_API_KEY`. If the mode is anything else, exit 1 and log that the key file is not mode 600. Never print the file contents.
3. If `ENMAAS_API_KEY` is still empty, exit 1 and log that it is missing from `~/.cursor/agentic-os.env`.
4. Require `uv`, `opencode`, and `agent` on `PATH`. A missing one exits 1 with the name of the missing program.
5. If `CURSOR_API_KEY` is empty, run `agent status`. When the status is `Not logged in`, write a warning that Cursor runs need `agent login` or `CURSOR_API_KEY`, then continue. OpenCode runs still start.
6. `exec` `uv run --project <repo> nova runner`.

The wrappers are Bash 3.2 compatible (`/bin/bash` on macOS): no `mapfile`, no associative arrays.

After a `nova.toml` change, both agents are kickstarted. The page keeps its config in memory until then.

```bash
launchctl kickstart -k "gui/$(id -u)/com.nova.serve"
launchctl kickstart -k "gui/$(id -u)/com.nova.runner"
```

## Repo files

These are added. `scripts/install.sh` and `scripts/install-service.sh` stay as they are, so the Fedora systemd installer is unchanged.

| File | Role |
|---|---|
| `scripts/nova-launchd-wrapper.sh` | `serve` or `runner` argument. The LaunchAgent entrypoint. |
| `scripts/install-nova-launchagents.sh` | macOS only. Writes and bootstraps the two plists. `--uninstall` unloads and removes them. Exits 2 on any other OS. |
| `scripts/configure-nova-travis.sh` | Pulls `qwen3.5:9b` when it is missing, creates the empty workspace directory, writes `nova.toml` only when absent, builds the UI, then runs the LaunchAgent installer. |
| `docs/TRAVIS-MACOS-SETUP.md` | Operator note: paths, kickstart, logs, and the check below. |

`configure-nova-travis.sh` steps, in order:

1. On arm64, `uv python install cpython-3.13-macos-aarch64` and `uv sync --python` that interpreter. An x86_64 CPython 3.13 already on the machine matches `.python-version` and cannot install the arm64 wheels. On any other machine, `uv python install 3.13` when 3.13 is not already available, then `uv sync`.
2. `npm --prefix ui ci` when `ui/package-lock.json` exists, otherwise `npm --prefix ui install`, then `npm --prefix ui run build`.
3. Require `curl -fsS http://127.0.0.1:11434/api/tags`. On failure, exit 1 and tell the operator to start the existing Ollama container (`podman start ollama`).
4. `ollama pull qwen3.5:9b` when that name is absent from `ollama list`. Do not remove `qwen3:14b` or `nomic-embed-text`.
5. Create `~/.local/share/nova/workspace` when it is missing.
6. Write `~/.config/nova/nova.toml` only when that file is absent.
7. Run `scripts/install-nova-launchagents.sh`.

The configure script does not run `nova skills install` and does not run `nova agents install`. Skills stay out of `~/.claude/skills`, and Nova's MCP entry is not added to `~/.cursor/mcp.json`.

## When something fails

| Condition | What happens |
|---|---|
| Missing `uv`, `opencode`, `agent`, or `ENMAAS_API_KEY` | Runner wrapper exits 1. The log names the gap and does not include the key. Launchd retries after 10 seconds. |
| Key file exists but is not mode 600 | Runner wrapper exits 1. The log says the mode is wrong. The file is not read. |
| EnMaas rejects a run, or Cursor is not logged in | That run is marked failed on the run page. The runner process stays up. The other backend still starts. |
| Ollama is down at configure time, or `ollama pull qwen3.5:9b` fails | The configure script exits 1. The LaunchAgents are not installed. `qwen3:14b` and `nomic-embed-text` are left as they were. |
| Ollama is down while Nova is running | Note answers fail preflight. EnMaas and Cursor runs still start. |
| Port 4700 is taken | `nova serve` exits. The log shows the error. Launchd retries after 10 seconds. |
| `nova.toml` edited | The running page keeps the old config until both agents are kickstarted. |

## Check

Done means all of the following:

1. `launchctl print gui/$(id -u)/com.nova.serve` and `com.nova.runner` show the jobs running.
2. `curl -fsS http://127.0.0.1:4700/api/health` succeeds.
3. `curl -fsS http://127.0.0.1:3888/api/health` still succeeds.
4. `uv run nova preflight` prints no `fail`. Home and Kitchen are `off`. Voice, hands-free, and the player pass because they are switched off. Jev passes because its switches are off. The brain line passes on `qwen3.5:9b`. `ollama list` still shows `qwen3:14b` and `nomic-embed-text`. `warn` is expected on Nova's bundled skills (they are not installed), on `agents mcp` (Nova's MCP server is not registered), and on the review queue when its folder is absent. Herdr missing is a `warn`; herdr present and answering is a `pass`. Preflight itself starts one ask-mode run (`Reply with the single word ready.`) and one agent-mode run that it stops (`sleep 120`). Both use Automatic, so they use `enmaas/rits/zai-org/glm-5-3`, and both use the empty default workspace. The skill-tool probe must pass: Nova's scan refuses the probe skill.
5. The New Run form lists OpenCode models and Cursor.
6. One Cursor run in ask mode, aimed at the empty default workspace, starts and finishes. Its files are unchanged because ask mode does not edit.

## Tests

Add a test beside `tests/test_install_sh.py` that runs `scripts/nova-launchd-wrapper.sh` with a fake `PATH` and a temporary env file:

- `runner` with `uv`, `opencode`, and `agent` present and `ENMAAS_API_KEY` set execs `nova runner`. The key value is not printed. A second variable in the same env file is not exported.
- `runner` with the key unset and no key file exits 1, and the message names `ENMAAS_API_KEY`.
- `runner` with a key file whose mode is not `600` exits 1 and does not print the file contents.
- `runner` with `agent status` printing `Not logged in` and no `CURSOR_API_KEY` still execs `nova runner`.
- `install-nova-launchagents.sh` exits 2 when `uname` is not Darwin. The test supplies a fake `uname`.

## Out of scope

- Changing the Linux installer or the systemd units.
- Installing Nova's skills, or registering Nova's MCP server with Cursor, Claude, OpenCode, or Codex.
- Home Assistant, Kitchen, voice, the player, and Jev.
- Removing `qwen3:14b` or `nomic-embed-text`, or pulling any Ollama model other than `qwen3.5:9b`.
- Adding a TypeSafe key, or turning any `[jev]` switch on.
- Replacing or reconfiguring `com.agentic-os.agent-runner`.
- A live catalog beyond what `opencode models` already prints.
