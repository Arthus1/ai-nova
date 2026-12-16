# Nova vault MCP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let Nova read every markdown note in the Obsidian vault, and let a Nova run read and write vault notes and Open Brain thoughts through the MCP servers Cursor already uses.

**Architecture:** The notes page stays a local search. `whole = true` indexes the rest of the vault for the chat's **Whole vault** switch and does not write files. Writes go through a run. OpenCode does not read `~/.cursor/mcp.json`, so a small allowlisted launcher starts only the `obsidian` and `open-brain` servers from that file. Cursor runs keep using `agent`, which on this Mac already lists those servers as ready. Nova does not register its own MCP server.

**Tech Stack:** Bash 3.2, Python 3.13, Nova's existing LaunchAgent wrapper, Cursor `agent`, OpenCode `opencode mcp add`.

## Global Constraints

- Do not run `nova skills install` or `nova agents install`. Do not add a `nova` entry to `~/.cursor/mcp.json`.
- Do not pass `agent --approve-mcps`. That flag approves every ready server, including Slack, GitHub, and Jira.
- The allowlist is exactly `obsidian` and `open-brain`. Any other name exits 2.
- Do not print API keys, tokens, or the contents of `mcp.json` `env` values. Do not copy those values into the repo, `nova.toml`, a plist, or a log line.
- Do not commit or push unless Travis asks in that turn. The commit commands below are for him.
- Leave Linux `scripts/install.sh` and the systemd units unchanged.
- Leave Jev, Home, Kitchen, and the player off.
- `~/.config/nova/nova.toml` is edited in place. `configure-nova-travis.sh` must keep refusing to overwrite an existing file.
- Bash 3.2: no `mapfile`, no associative arrays.
- Ask mode stays read-only (`agent --mode ask`, OpenCode `--agent plan`). Vault writes require agent mode.

---

### Task 1: Allowlisted MCP launcher

**Files:**
- Create: `scripts/nova-mcp-from-cursor.sh`
- Test: `tests/test_nova_mcp_launch.py`

**Interfaces:**
- Consumes: `~/.cursor/mcp.json` key `mcpServers.<name>` with `command`, optional `args`, optional `env`. Override the file with `NOVA_MCP_JSON`.
- Produces: `scripts/nova-mcp-from-cursor.sh obsidian|open-brain` execs that server. Exit 2 for any other name. Exit 1 when the file or the server entry is missing. The process environment is the current environment plus that entry's `env`. Nothing from `env` is written to stdout or stderr.

- [ ] **Step 1: Write the failing test**

```python
"""The MCP launcher allowlists two servers and never prints env values."""
import json
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LAUNCH = REPO / "scripts" / "nova-mcp-from-cursor.sh"


def test_obsidian_entry_is_execd_without_printing_the_key(tmp_path):
    home = tmp_path / "home"
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    log = tmp_path / "ran.log"
    stub = bin_dir / "stub-mcp"
    stub.write_text(
        "#!/bin/bash\n"
        f'if [ -n "${{OBSIDIAN_API_KEY:-}}" ]; then echo HAS_KEY >> {log}; fi\n'
        f'echo "VALUE:${{OBSIDIAN_API_KEY:-}}" >> {log}\n'
    )
    stub.chmod(0o755)
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({
        "mcpServers": {
            "obsidian": {"command": str(stub), "args": [], "env": {"OBSIDIAN_API_KEY": "super-secret-token"}},
            "slack-local": {"command": str(stub), "env": {"SLACK_TOKEN": "also-secret"}},
        }
    }))
    done = subprocess.run(
        ["/bin/bash", str(LAUNCH), "obsidian"],
        env={"PATH": "/usr/bin:/bin", "HOME": str(home), "NOVA_MCP_JSON": str(config)},
        capture_output=True, text=True, timeout=15,
    )
    assert done.returncode == 0, done.stderr
    assert "super-secret-token" not in done.stdout + done.stderr
    ran = log.read_text()
    assert "HAS_KEY" in ran
    assert "super-secret-token" in ran


def test_any_other_server_is_refused(tmp_path):
    config = tmp_path / "mcp.json"
    config.write_text('{"mcpServers": {"slack-local": {"command": "true"}}}')
    done = subprocess.run(
        ["/bin/bash", str(LAUNCH), "slack-local"],
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "NOVA_MCP_JSON": str(config)},
        capture_output=True, text=True, timeout=15,
    )
    assert done.returncode == 2
    assert "only obsidian or open-brain" in done.stderr
    assert "also-secret" not in done.stdout + done.stderr
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_nova_mcp_launch.py -q`

Expected: FAIL because `scripts/nova-mcp-from-cursor.sh` does not exist.

- [ ] **Step 3: Write the launcher**

```bash
#!/bin/bash
# Start one MCP server whose definition already lives in ~/.cursor/mcp.json.
# Allowlist: obsidian, open-brain. Never print env values.
set -euo pipefail

name="${1:-}"
case "$name" in
  obsidian|open-brain) ;;
  *) echo "nova-mcp: only obsidian or open-brain" >&2; exit 2 ;;
esac

file="${NOVA_MCP_JSON:-$HOME/.cursor/mcp.json}"
if [ ! -f "$file" ]; then
  echo "nova-mcp: missing $file" >&2
  exit 1
fi

exec python3 - "$file" "$name" <<'PY'
import json, os, sys
path, name = sys.argv[1], sys.argv[2]
try:
    with open(path) as handle:
        servers = json.load(handle).get("mcpServers") or {}
    server = servers[name]
except (OSError, json.JSONDecodeError, KeyError) as exc:
    print(f"nova-mcp: {name} is not in {path} ({type(exc).__name__})", file=sys.stderr)
    raise SystemExit(1)
cmd = server.get("command")
args = server.get("args") or []
if not isinstance(cmd, str) or not cmd or not isinstance(args, list):
    print(f"nova-mcp: {name} has no command", file=sys.stderr)
    raise SystemExit(1)
env = os.environ.copy()
extra = server.get("env") or {}
if not isinstance(extra, dict):
    print(f"nova-mcp: {name} env is not a map", file=sys.stderr)
    raise SystemExit(1)
for key, value in extra.items():
    env[str(key)] = str(value)
os.execvpe(cmd, [cmd, *args], env)
PY
```

`chmod +x scripts/nova-mcp-from-cursor.sh`

- [ ] **Step 4: Run the test to verify it passes**

Run: `uv run pytest tests/test_nova_mcp_launch.py -q`

Expected: PASS

- [ ] **Step 5: Stop for a commit**

Travis commits when he asks. Suggested message: `feat: launch only the obsidian and open-brain MCP servers`.

---

### Task 2: Health check for the vault servers

**Files:**
- Modify: `scripts/health-check-nova.sh`
- Modify: `scripts/start-nova.sh`
- Test: `tests/test_nova_ops.py`

**Interfaces:**
- Consumes: Task 1 is not required for this check. The check only looks at ports and at whether `mcpServers` contains the two names.
- Produces: `health-check-nova.sh` gains a `Vault MCP` section. Obsidian `https://127.0.0.1:27124/` and Supabase `http://127.0.0.1:54321/rest/v1/` are warnings when down, because the notes page still answers from the local index. `whole = true` missing is a warning. A present `env` value is never printed. `start-nova.sh` prints the same two warnings and still starts Nova.

- [ ] **Step 1: Write the failing test**

Add this test to `tests/test_nova_ops.py`. The planted key must not appear. A missing Obsidian port is a warning, not a crash.

```python
def test_health_check_warns_when_obsidian_is_down_and_hides_mcp_env(tmp_path):
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    (home / ".config" / "nova").mkdir(parents=True)
    (home / ".config" / "nova" / "nova.toml").write_text(
        '[brain]\nboot = "ollama:qwen3.5:9b"\n'
        '[jev]\nlanes = "off"\nsupervise = "off"\ncommands = "off"\n'
        '[vault]\ninclude = ["AI Brain"]\n'
    )
    (home / ".local" / "share" / "nova" / "workspace").mkdir(parents=True)
    (home / ".cursor").mkdir()
    (home / ".cursor" / "mcp.json").write_text(
        '{"mcpServers": {"obsidian": {"command": "npx", "env": {"OBSIDIAN_API_KEY": "super-secret-token"}},'
        ' "open-brain": {"command": "true"}}}'
    )
    for name in ("curl", "launchctl"):
        path = home / ".local" / "bin" / name
        path.write_text("#!/bin/bash\nexit 1\n")
        path.chmod(0o755)
    done = subprocess.run(
        ["/bin/bash", str(HEALTH)],
        env={"HOME": str(home), "PATH": "/usr/bin:/bin", "NOVA_ENMAAS_KEY_FILE": str(tmp_path / "no-key")},
        capture_output=True, text=True, timeout=30,
    )
    combined = done.stdout + done.stderr
    assert "super-secret-token" not in combined
    assert "Obsidian REST" in combined
    assert done.returncode == 1
```

The existing test `test_health_check_does_not_print_a_key_file` uses a home with no `nova.toml`. Leave it as it is. This new test needs `python3` on `/usr/bin` or `/bin` is not enough: the health script's model check calls `python3`. The new test does not need that path to pass if curl's stub fails before the model loop. Assert the Obsidian warning from the new section, which runs even when curl fails.

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_nova_ops.py::test_health_check_warns_when_obsidian_is_down_and_hides_mcp_env -q`

Expected: FAIL because the output does not contain `Obsidian REST`.

- [ ] **Step 3: Add the section**

In `scripts/health-check-nova.sh`, after the `Neighbors` section and before the results summary, add:

```bash
section "Vault MCP"
mcp_json="$HOME/.cursor/mcp.json"
if [ -f "$mcp_json" ] && python3 -c 'import json,sys; d=json.load(open(sys.argv[1])).get("mcpServers") or {}; missing=[n for n in ("obsidian","open-brain") if n not in d]; sys.exit(0 if not missing else 1)' "$mcp_json"; then
  pass "mcp.json names obsidian and open-brain"
else
  warn "mcp.json is missing obsidian or open-brain"
fi
obs_code=$(curl -k -s -o /dev/null -w '%{http_code}' --max-time 3 https://127.0.0.1:27124/ || true)
if [ "$obs_code" = "000" ] || [ -z "$obs_code" ]; then
  warn "Obsidian REST is not answering on :27124 (open Obsidian)"
else
  pass "Obsidian REST answered on :27124 ($obs_code)"
fi
sb_code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:54321/rest/v1/ || true)
if [ "$sb_code" = "000" ] || [ -z "$sb_code" ]; then
  warn "Supabase is not answering on :54321 (run ~/start-ai-brain.sh)"
else
  pass "Supabase answered on :54321 ($sb_code)"
fi
if [ -f "$conf" ] && grep -q 'whole = true' "$conf"; then
  pass "vault whole is on"
else
  warn "vault whole is off — the notes page searches AI Brain only"
fi
```

`curl` failing must not abort the script. `set -u` is already on. Do not `set -e` in this file.

In `scripts/start-nova.sh`, after Ollama is up and before the LaunchAgent block, print a warning and continue when either port is down:

```bash
obs_code=$(curl -k -s -o /dev/null -w '%{http_code}' --max-time 3 https://127.0.0.1:27124/ || true)
sb_code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:54321/rest/v1/ || true)
if [ "$obs_code" = "000" ] || [ -z "$obs_code" ]; then
  echo "WARN Obsidian REST is not answering on :27124. Vault reads from a run need Obsidian open." >&2
fi
if [ "$sb_code" = "000" ] || [ -z "$sb_code" ]; then
  echo "WARN Supabase is not answering on :54321. Open Brain reads need ~/start-ai-brain.sh." >&2
fi
```

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_nova_ops.py tests/test_nova_launchd.py -q`

Expected: PASS. The new test's curl stub makes the Obsidian line a warning. Confirm the planted string is absent.

- [ ] **Step 5: Stop for a commit**

Suggested message: `feat: warn when Obsidian or Supabase is down`.

---

### Task 3: Turn on whole-vault read and register the two OpenCode servers

This task edits files outside the repo. Do not commit `nova.toml` or `opencode.json`.

**Files:**
- Modify on this Mac only: `~/.config/nova/nova.toml`
- Modify on this Mac only: `~/.config/opencode/opencode.json` via `opencode mcp add`
- Modify: `docs/TRAVIS-MACOS-SETUP.md`

**Interfaces:**
- Consumes: `scripts/nova-mcp-from-cursor.sh` from Task 1.
- Produces: the notes page can search the whole vault after `com.nova.serve` restarts. `opencode mcp list` shows `obsidian` and `open-brain`. The EnMaas `providers` block is still present.

- [ ] **Step 1: Back up the OpenCode config**

```bash
cp -p ~/.config/opencode/opencode.json ~/.config/opencode/opencode.json.bak-vault-mcp
```

The file contains comments. `opencode mcp add` must leave the `providers` block and the `model` line in place. If either disappears, restore the backup and stop.

- [ ] **Step 2: Register the two servers without putting secrets on the command line**

```bash
repo="$HOME/Github/ai-nova"
opencode mcp add --global obsidian -- "$repo/scripts/nova-mcp-from-cursor.sh" obsidian
opencode mcp add --global open-brain -- "$repo/scripts/nova-mcp-from-cursor.sh" open-brain
opencode mcp list
```

Expected: both names are listed. `grep` the config for `providers` and `glm-5-3` and confirm they are still there. Do not `grep` for key values. Do not add Slack, GitHub, or Jira.

- [ ] **Step 3: Index the rest of the vault**

Add this line under the existing `[vault]` table in `~/.config/nova/nova.toml`:

```toml
whole = true
```

Leave `include = ["AI Brain"]`. Do not add an `exclude` entry unless a folder must never be read. Hidden folders such as `.obsidian` are already skipped.

Restart the page so it reindexes. The first start is slow.

```bash
launchctl kickstart -k "gui/$(id -u)/com.nova.serve"
```

Wait until `curl -fsS http://127.0.0.1:4700/api/health` succeeds. Then open the page. The composer shows **AI Brain** and **Whole vault**. Each visit still starts on **AI Brain**.

- [ ] **Step 4: Document the operator steps**

Add a "Vault read and write" section to `docs/TRAVIS-MACOS-SETUP.md` with these facts and no secret values:

- `whole = true` is a local `nova.toml` edit. The notes page reads the whole vault only after choosing **Whole vault**. It does not write notes.
- Vault writes are an agent-mode run. Ask mode stays read-only.
- OpenCode reaches Obsidian and Open Brain through `scripts/nova-mcp-from-cursor.sh`. Cursor reaches them through `~/.cursor/mcp.json`, which `agent mcp list` already shows as ready.
- Obsidian must be open (Local REST API on port 27124). Open Brain needs `~/start-ai-brain.sh` so Supabase and Ollama are up.
- Do not run `nova agents install`. Do not pass `--approve-mcps`.

- [ ] **Step 5: Stop for a commit**

Only `docs/TRAVIS-MACOS-SETUP.md` belongs in git. Suggested message: `docs: how Nova reaches the vault through MCP`.

---

### Task 4: Prove a run can read, then write, one note

Do this by hand on this Mac. Do not automate a write into the real vault from the test suite.

**Files:**
- None in git. The proof is the run record under `~/.local/share/nova/runs.db`.

- [ ] **Step 1: Read through the Cursor backend**

Create an agent-mode run on the page. Backend Cursor. Folder `~/.local/share/nova/workspace`. Prompt:

```text
Using the obsidian MCP, read the note Projects/Nova-AI/Nova-AI.md and quote its Purpose section. Do not create or edit any note.
```

Expected: the run finishes and the reply contains the Purpose text. If the run says it has no Obsidian tools, stop. `agent mcp list` must show `obsidian: ready`. Do not add `--approve-mcps` to `src/nova/backends.py`.

- [ ] **Step 2: Read through OpenCode**

Create an agent-mode run. Backend OpenCode. Same folder. Same prompt, and add: `Also call the open-brain MCP search_thoughts for "Nova AI" and quote one thought id.`

Expected: a vault quote and a thought id. `opencode mcp list` shows both servers. If the server fails to spawn, read `~/Library/Logs/nova-runner.log` for the launcher's stderr. The log must not contain a key.

- [ ] **Step 3: Write one scratch note**

Only after both reads work. Agent-mode, Cursor, same empty folder. Prompt:

```text
Using the obsidian MCP, create Projects/Nova-AI/MCP-Scratch.md with the single line "nova mcp scratch". Do not edit any other note.
```

Expected: the file exists in the vault and contains that line. Delete `Projects/Nova-AI/MCP-Scratch.md` in Obsidian after you have seen it. Do not leave the scratch note in the vault.

- [ ] **Step 4: Health check**

```bash
~/health-check-nova.sh
```

Expected: the notes page, runner, Obsidian REST, and Supabase lines pass or warn. No key text in the output.

---

## Self-review

- Spec coverage: notes-page read is Task 3 (`whole = true`). Notes-page write stays out of the local model on purpose. Run read and write are Task 4. Startup warnings are Task 2. OpenCode config is Task 3. Cursor does not get `--approve-mcps`. Nova's own MCP server is not installed.
- The launcher refuses every server except the two names. Secrets stay in `~/.cursor/mcp.json`.
- A Cursor run can still call Slack, GitHub, and Jira because those servers are already ready in `agent mcp list`. This plan does not disable them. Narrowing Cursor's list is a separate change.
- Open Brain search embeds the question on the same Ollama Nova uses for notes. That adds time to a run. It does not speed up the notes page.
