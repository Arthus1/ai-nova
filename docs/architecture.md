# How NOVA is built

The short tour is in the [README](../README.md#how-it-works); every feature is in [features.md](features.md).
This page is for anyone who wants to know what runs where, what talks to what, and where to change things.

## The pieces

```text
browser (127.0.0.1:4700) ─┐
phone (HTTPS, opt-in) ────┼─► nova  (uv run nova serve)
"hey NOVA" (microphone) ──┘     ├─ page + API (FastAPI, React UI)
                                ├─ chat turn + command sorter ──► Ollama (local models), Jev (optional)
                                ├─ memory, skills, backlog, schedules
                                ├─ player ──► mpv + yt-dlp
                                ├─ Home module ──► your Home Assistant
                                ├─ Kitchen module ──► Lidl Monsieur Cuisine
                                └─ voice: listen worker + voice worker (Whisper, Piper), only while on

                              nova-runner
                                ├─ agent runs (Claude Code, opencode, Cursor, Codex)
                                ├─ scheduled chores
                                └─ run supervisor (Jev, optional)

                              herdr (optional) ◄── nova reads panes and agent states, sends your words after a yes

coding agents ──► MCP server `nova` (bin/nova-mcp.py) ──► nova's API (memory_*, home_*, media_*, skill_*, …)
your notes vault ──► read by nova (never changed)
```

- **`nova`** (`src/nova/serve.py`, `api.py`) is one process: the web page, the API, the chat turn, voice and
  the player. It listens on 127.0.0.1 only; `[remote]` adds an HTTPS listener with a password for the home
  network.
- **`nova-runner`** (`runner.py`) does the slow work: the core only queues a run (`runs.py`), the runner starts
  the agent CLI, streams its steps into `runs.db`, retries on another agent when one fails or hits a limit, and
  fires due schedules every 30 seconds (`schedules.py`).
- **The MCP server** (`bin/nova-mcp.py`) gives every coding agent the same memory, devices, player, skills and
  kitchen tools, all through NOVA's API, so the same rules and logs apply to an agent as to you.
  `uv run nova agents install mcp` registers it as `nova` with each installed agent (`~/.claude.json`, opencode's
  `opencode.json`, `~/.cursor/mcp.json`, `~/.codex/config.toml`), backing each file up first and leaving a `nova`
  entry that points elsewhere alone; preflight's `agents mcp` line says which agent still lacks it.
- **Voice** runs only while it is switched on: a listen worker records the microphone and cuts it into
  utterances, and one voice worker holds the Whisper and Piper models.

## A sentence, from your mouth to an action

1. **Hearing.** The listen worker hands an utterance to Whisper (in memory, never written to disk). Text without
   "hey NOVA" is dropped at once: not stored, logged or sent. Typed chat skips this step.
2. **Sorting** (`commands.py`), cheapest first:
   - **Fixed phrases**, in code: "stop", "next", "play it again", "remember that …", "play some music". No model,
     instant, and final.
   - **Jev**, when you added a key: one typed request with the sentence alone; Jev picks the kind (home, play,
     run, schedule, todo, read, …) and which of your words are the device, the title or the time. It picks; it
     never writes the command. No answer in 2 seconds: the next step.
   - **The local model**, through Ollama, sorts what is left.
   - Not sure: NOVA asks you, it does not guess.
3. **Resolving, in code.** A device name is matched against Home Assistant's own list; "this song" becomes the
   player's title and link; "my saved playlist" becomes the fact in memory that holds a YouTube link; time words
   become a date or a cron line (`timewords.py`).
4. **Asking first.** A device change, a new run, a schedule, a message to an agent in herdr or a new Claude tab
   is read back ("Turn off TV Lights (light.tv_lights). Go ahead?") and waits for a clear yes. Locks and alarms are refused by voice unless
   you allow it. Playing music acts at once (it is easy to undo).
5. **Acting and answering.** The answer is spoken (Piper) or shown, and recorded with the conversation.

A question that is not a command is answered from your notes: the index (`index.py`) finds the few passages
that cover it, and the brain (the local model, or Claude if you switched) writes one to three sentences with
the sources listed.

## How a run works

The core only records a run (`runs.py`); `nova-runner` (`runner.py`) does the work, at most `[runs] max_parallel`
at a time (2 by default).

1. **Queued.** The run is saved in `nova.db` with its prompt, skills, files, mode and backend choice. On
   *Automatic* the backend is picked when it starts (Jev's lane if set up, else opencode when it is installed, else Claude; a reply stays with the agent that owns
   the session).
2. **Prepared** (project runs only, `projects.prepare`): for every repo a `git worktree` on the branch
   `nova/<change-id>` from its base branch, in `~/.local/share/nova/projects/<project-id>/<change-id>/<repo>/` (the change id is the id of the run that
   started it; replies and resumes reuse the change, a restart makes a fresh one); the repo's setup
   command runs there; a `CLAUDE.md` and an `AGENTS.md` at the top describe the project, each repo's role, base
   branch and test command, and the rules (change what the task needs, commit in each repo, run the tests, never
   push or switch branches). *Work in place* links your own checkouts instead, with rules that say "don't commit".
3. **Running.** The runner starts the agent CLI in that folder (or the run's folder for a folder run) and streams
   its steps, tokens and cost into `run_events`; `agentstream.py` turns each CLI's output into the same steps.
   Jev's supervisor, if set up, looks every few minutes for a run that waits for you or is stuck.
4. **Finished, error or cancelled.** On *Automatic*, an opencode run that fails or returns nothing is retried once
   on Claude, and a Claude run that hits its usage limit is retried once on opencode. A reply continues the same agent session as a new run.
   A reply that goes back to before a later message resumes the session as it was after an earlier run's answer,
   as a new session (`runs.resume_at`, Claude Code's `--resume-session-at` with `--fork-session`); the later runs
   stay in the conversation but are no longer on its path. Compact now is a reply whose whole message is
   `/compact`.
5. **Wrapped up** (project runs, `projects.wrap_up`): what the agent left uncommitted is committed as
   `NOVA <change-id>: <first line of the task>`, then each repo's test command runs and its exit code and output
   tail are kept. Each repo's commits before and after the run are recorded per run, so the diff review can show
   what one message alone changed.
6. **Merge all or Discard** (`projects.merge_all`, `discard`). Merge checks every changed repo first (base branch
   still there, the change still a fast-forward of it, no uncommitted work in your checkout of that branch), then
   moves each base branch; if one fails, the ones already moved are put back, so it is all or nothing. Both end by
   removing the worktrees and the `nova/…` branches. Nothing is ever pushed.

## Models: what runs where

| Job | Default | Leaves the machine? |
|---|---|---|
| Answer from notes, small talk | Ollama, `qwen3.5:9b` (`[brain] boot`) | No. Only if you switch the brain to Claude |
| Sort a sentence into a command | Jev if set up, else the local model | The sentence only, to Jev, when you added a key |
| Hear and speak | Whisper `small`, Piper `en_US-lessac-medium` | No (models download once) |
| Summarise a terminal pane | the local model only | Never |
| Agent runs | the agent you pick (opencode, Claude Code, …) | Yes, to that agent's provider |
| Memory pass every 6 hours | the local model proposes facts | Jev may judge them, if set up |

Every outside connection goes through one gate (`net.Outbound`) with a stated reason; `uv run nova drill` shows
what a question touched.

## Jev (optional)

Jev ([TypeSafe](https://typesafe.ai)) answers typed questions, a choice from options NOVA gives or a yes/no, in
about 0.3 seconds. NOVA uses it where a decision is closed and speed matters:

| Use | Switch in `[jev]` | What it changes |
|---|---|---|
| Sort a chat or voice sentence | `commands` | faster, steadier commands than a small local model; fewer "which one?" questions |
| Where an Automatic run starts | `lanes` | easy work on a free opencode model, hard work on Claude |
| Watch running agents | `supervise` | flags a run that waits for you, is stuck, or is out of its depth |
| Your coding agents' hooks (`nova agents install`) | `turn`, `gate`, `memory`, `review` | the memory facts that matter per message, a second opinion on risky shell commands, a gate on which facts get stored |
| `jevq` on the command line | — | `find` / `check` / `pick` over big output, so an agent reads 5 lines instead of 500 |

Each switch is `on`, `shadow` (decide and log only, to compare before trusting it) or `off`, and each has a daily
cap. Every use fails open: no key, no network, an error or a slow answer means NOVA does what it would do without
Jev. Text is redacted before it leaves (keys, emails, long tokens, phone numbers), logs in
`~/.local/share/nova/jev/` hold decisions, never the text, and Jev only picks: NOVA's code decides what happens.

Set it up with a key in `~/.config/nova/nova.env` (`TYPESAFE_API_KEY=…`, mode 0600) and
`env_file = "~/.config/nova/nova.env"` under `[jev]`. `uv run nova preflight` and the Overview show whether it
answers.

## Modules

Home and Kitchen are optional (`[home] enabled`, `[kitchen] enabled`; `uv run nova module add|remove`,
`modules.py`). A module that is off has no API routes, no menu item, no MCP tools and no commands; removing one
moves its data files (settings, logins) into `~/.local/share/nova/backups/` and adding it back restores them.
To write a new one, see [modules.md](modules.md).

## Where things live

| What | Where |
|---|---|
| Settings | `~/.config/nova/nova.toml` (every option in [config/nova.example.toml](../config/nova.example.toml)); secrets in an env file you name |
| Conversations, runs | `~/.local/share/nova/runs.db` |
| Memory facts | `~/.local/share/nova/memory.db` (`memstore.py`, `/api/memory/*`) |
| Player's last item | `~/.local/share/nova/player/last.json` |
| Your notes | your vault, read only (the Backlog file is the one exception, written with a version check) |
| Skills | `~/.claude/skills/`, written only through NOVA so the security scan runs first |

## Changing NOVA

Python 3.13 with uv in `src/nova/`, React + TypeScript in `ui/`. Tests: `uv run pytest -q` and
`npm --prefix ui test`; they use fakes for Home Assistant, mpv, yt-dlp, the agents, the microphone and Jev, and
never touch the real ones. "Done" means `uv run nova preflight` passes. See [CONTRIBUTING.md](../CONTRIBUTING.md).
