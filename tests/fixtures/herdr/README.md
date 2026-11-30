# Recorded herdr answers

Recorded 2026-11-26 from a real **herdr 0.9.5** (protocol 22), in a scratch setup only:
`HOME=<scratch dir> herdr server` (headless), after `HOME=<scratch dir> herdr status` showed the socket
inside the scratch dir. The owner's herdr (`~/.config/herdr/`) was never used. The scratch server was stopped
with `herdr server stop` and the scratch dir deleted. Paths in the answers are the scratch dir's.

`tests/fake_herdr.py` prints these files as its default answers. JSON files were pretty-printed with
`python3 -m json.tool`; nothing else was changed.

## The session that was recorded

`workspace create --label nova` (pane `w1:p1`, tab `w1:t1` keeps herdr's default label `1`),
`tab create --label dotfiles` (pane `w1:p2`), `pane split w1:p1 --direction down` (pane `w1:p3`),
`pane rename w1:p3 tests`, `pane run w1:p3 "echo hello from tests; printf 'line two\n'"`,
`pane run w1:p2 "sleep 300"`. No real agent was started: two were declared with herdr's own
`pane report-agent <pane> --source rec --agent claude|codex --state working|blocked`, and the first was named
with `agent rename w1:p1 reviewer`. The answers are herdr's; only the agents' presence was reported by hand.

## Files

| File | Command | Notes |
|---|---|---|
| `pane_list.json` | `pane list` | no tab or workspace label, no process; `label` only on a renamed pane; `agent` (the kind) only where one is |
| `tab_list.json` | `tab list` | `label` per tab id (default: its number) |
| `workspace_list.json` | `workspace list` | `label` per workspace id |
| `agent_list.json` | `agent list` | `agent` = kind, `agent_status`, `name` only when given; taken while `codex` was `blocked` |
| `pane_read.txt` | `pane read w1:p3 --source recent --lines 60 --format text` | **plain text, not JSON** |
| `pane_process_info.json` | `pane process-info --pane w1:p2` | `foreground_processes[].name` = `sleep`; `shell_pid` |
| `pane_process_info_idle.json` | `pane process-info --pane w1:p3` | at the prompt: the foreground process is the shell (`pid == shell_pid`) |
| `pane_split.json` | `pane split w1:p1 --direction down --cwd … --no-focus` | the new pane in `.result.pane` |
| `pane_rename.json` | `pane rename w1:p3 tests` | |
| `error_server_not_running.json` | `pane list` with the scratch server stopped | printed on **stderr**, exit 1 (every herdr error is) |

| `agent_prompt.json` | `agent prompt w1:p1 third --wait --until working --until blocked --timeout 5000` | exit 0; the agent as it is now in `.result.agent` (`agent_status` = `working`) |
| `error_agent_blocked.json` | the same, to the `blocked` agent | stderr, exit 1, at once: nothing was typed |
| `error_agent_prompt_stalled.json` | the same, while the agent stayed `idle` (`--timeout 8000`) | after ~5 s: the text **was** typed |
| `error_agent_prompt_timeout.json` | the same with `--timeout 5000`, agent staying `idle` | code `timeout` after 5 s (the caller's timeout came first): the text **was** typed |
| `error_agent_not_found.json` | `agent prompt nosuch …` | code `agent_not_found` |

`pane run` printed nothing on stdout and exited 0; the fake does the same. `pane_list.json` was taken a moment
after `agent_list.json`, when herdr already showed `codex` as `done` (an `idle` report it had not seen yet).

## What NOVA reads (`src/nova/terminals.py`)

- `Pane`: `pane_id`, `label` (→ name), `tab_id` → tab `label`, `workspace_id` → workspace `label`,
  `foreground_cwd` (else `cwd`), `focused`, `agent`.
- `Agent`: `name` (else `pane_id` as the target, the kind as the spoken name), `pane_id`, `agent_status`, and
  where it is: the tab label, or the workspace label when the tab has only its number.

## Phase 2 recordings (`agent prompt`)

Recorded the same way (scratch `HOME`, with `env -i` so no `HERDR_*` variable of the owner's session reached the
scratch herdr; `herdr status` showed the socket inside the scratch dir). A pane ran a harmless `cat` renamed
`claude` (herdr requires the agent to be the pane's foreground process: otherwise `agent_not_ready`), and its
state was declared with `pane report-agent`; `working` was reported 1 s after the prompt for the success case.
Targets are the pane id or the agent's name (both worked). herdr's parser takes the two words after `prompt` as
target and text even when the text starts with `-` (`--help`, `--wait`, `-v` were all taken as text); `--` is
not supported. The scratch server was stopped and the dir deleted.

## A new Claude in its own tab (`tab create`, `agent start`)

Recorded the same way (scratch `HOME` under `/tmp/nh.*` (short, for the socket path), `env -i`, `herdr status`
showing the socket inside it; stopped and deleted afterwards). No real Claude was started: the scratch `PATH`
had a stand-in executable named `claude` (a bash loop printing `> ` and reading lines), which herdr detects by
the foreground process name. Paths in the answers are the scratch dir's.

| File | Command | Notes |
|---|---|---|
| `tab_create.json` | `tab create --workspace w1 --cwd <dir>/projects/demo --label "fix the flaky" --no-focus` | the new pane in `.result.root_pane`, the tab in `.result.tab` |
| `agent_start.json` | `agent start fix-the-flaky --kind claude --pane w1:p2 --timeout 15000` | exit 0 after ~4 s; `.result.agent` (`agent_status` `idle`, `interactive_ready`, `name`), `.result.argv` = `["claude"]` |
| `error_agent_start_timeout.json` | `agent start … --timeout 4000` in a tab whose `PATH` had no `claude` | after the timeout; the shell said `claude: command not found` |
| `error_agent_pane_busy.json` | `agent start` in the pane where the stand-in already ran | at once |
| `error_agent_name_taken.json` | `agent start` with a name already used | at once: names must be unique (NOVA adds 4 random hex digits) |

Also seen: `agent start` right after `tab create` worked (herdr waits for the shell); `--timeout` must be over
3000 ms (`invalid_agent_timeout`); `tab create --cwd` with a missing folder made the tab in the server's own
folder without an error; `agent prompt` to the stand-in typed the text into it (not into the shell), then
answered `timeout` because nobody reported `working` (as in Phase 2). `tests/fake_herdr.py` with `"state"`
adds the new tab, pane and agent to its lists, and marks the agent `working` after `agent prompt`.
