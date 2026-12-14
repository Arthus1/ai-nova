# Nova on this Mac

Nova runs beside the Agentic OS Dashboard. The page is http://127.0.0.1:4700. The dashboard stays at http://127.0.0.1:3888.

The design is `docs/superpowers/specs/2026-12-14-macos-launchd-design.md`.

## Paths

| Item | Path |
|---|---|
| Repo | `/Users/travis/Github/ai-nova` |
| Config | `~/.config/nova/nova.toml` (created only when missing) |
| Run data | `~/.local/share/nova/` |
| Default run folder | `~/.local/share/nova/workspace` |
| Notes | `/Users/travis/Documents/MBP-M3-RH/Obsidian-Work-Vault/Obsidian-Work` (`AI Brain` only) |
| EnMaas key name | `ENMAAS_API_KEY` in `~/.cursor/agentic-os.env`, or `/Users/travis/enmaas_key` when that file is mode `600` |
| Logs | `~/Library/Logs/nova-serve.log`, `~/Library/Logs/nova-runner.log` |

The notes brain is `ollama:qwen3.5:9b` in the existing Podman Ollama. `qwen3:14b` and `nomic-embed-text` stay installed for Open Brain. Jev's three switches are off.

## Install or refresh

```bash
cd /Users/travis/Github/ai-nova
scripts/configure-nova-travis.sh
```

That script installs a native arm64 CPython 3.13 when this Mac would otherwise pick an x86_64 3.13, pulls `qwen3.5:9b` when it is missing, builds the UI, writes `nova.toml` only when it is absent, and loads `com.nova.serve` and `com.nova.runner`.

After a `nova.toml` edit:

```bash
launchctl kickstart -k "gui/$(id -u)/com.nova.serve"
launchctl kickstart -k "gui/$(id -u)/com.nova.runner"
```

Remove the agents:

```bash
scripts/install-nova-launchagents.sh --uninstall
```

## Start and check

```bash
~/start-nova.sh
~/health-check-nova.sh
~/start-nova.sh --check-only
```

`start-nova.sh` starts the existing Ollama container when it is stopped, loads the LaunchAgents when they are missing, and restarts `com.nova.serve` once if the page does not answer. It does not rebuild the UI or rewrite `nova.toml`. `health-check-nova.sh` is read-only. `--heal` starts Ollama and the agents, then checks again. Neither script prints the EnMaas key.

The dashboard has no `/api/health`. A signed-in `GET /` on port 3888 is the neighbor check, and a miss is a warning. Nova keeps running when the dashboard is down.

`uv run nova preflight` should print no `fail`. Home and Kitchen are `off`. Jev passes because it is off. The brain line passes on `qwen3.5:9b`. `warn` on bundled skills and `agents mcp` is expected. The New Run form lists OpenCode models and Cursor. Automatic runs use `enmaas/rits/zai-org/glm-5-3`. Pick the folder for a real task. The default folder is empty on purpose.

Brain notes live in the Obsidian vault at `Projects/Nova-AI/`: `Nova-AI.md`, `How-Nova-Works.md`, and `Nova-AI-Quickstart.md`.
