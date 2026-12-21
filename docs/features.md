# NOVA: the full feature reference

The short version and the install steps are in the [README](../README.md).

A local assistant for one machine. It shows what it knows as a 3D graph, answers from your own notes, and
tells you where each answer came from and how long it took. It also runs coding agents, keeps the memory
they share, owns their skills and scheduled chores, and can control Home Assistant, play music, plan meals
and listen for "hey NOVA". Everything runs on your machine unless you pick a cloud brain.

## What it does

- **Brain room.** Your notes, memory facts and skills as a 3D graph, coloured by kind,
  with real counts. Click a node to read it; find any note by name.
- **Ask.** A question is answered from the passages that cover it, in one to three sentences.
  The answer lists its sources, and the camera flies to the note it came from. Small talk moves
  nothing.
- **Remember.** "Remember that …", "keep in mind …", "note to self …" or "don't let me forget …" stores a
  memory fact in NOVA's memory, and the answer reads back exactly what was saved ("Saved: …"). It understands
  what you point at: "remember this song" and "save the link to this playlist into your brain" keep the title and YouTube
  link that is playing, "remember the last playlist" the last one played, and "remember that" its own last answer. Too little to keep ("remember
  playlist") gets a question, and a fact that is already there gets "Already saved". The fact appears in the
  graph at once.
- **Player.** "Play some lofi music", "play the video …": NOVA searches YouTube with yt-dlp and plays the top
  result with mpv on this machine (sound only unless you ask for a video); "pause", "next", "louder" and "stop"
  work while it plays. "Play it again" replays the last item (kept across restarts) without a new search, and
  "play my saved playlist" plays one you remembered, by its link; with several, name it ("my saved indie
  playlist") or NOVA lists them. "Show me my favorite playlists" reads out the saved ones. Agents play through the `media_*` tools.
- **Brain switch.** Any model installed in Ollama, the model of a llama.cpp server when one is set
  (`[llamacpp] url`, see [llama-cpp.md](llama-cpp.md)), or Claude (haiku, sonnet, opus, fable) through the
  Claude Code CLI on your subscription. A Claude brain is marked "in the cloud" and lasts until
  you switch back or NOVA restarts.
- **Talks.** Every conversation, with sources and timings per answer. The list can be dragged wider (kept in the
  browser). Each conversation records who started it (`source`: you, or check for `nova preflight`'s test questions);
  **Clean up** deletes all preflight ones, all of them or picked ones with their turns (`POST /api/conversations/delete`,
  `scope` or `ids`, `dry_run` to count), never one with a question waiting for a yes.
- **Runs**. Agent runs on opencode (default), Claude, or Claude Code on a local
  model (Ollama or a llama.cpp server), executed by NOVA's own runner. Start one with the **Run** button (Ctrl+Enter), with
  "start a run: …", "/run …" or "/<skill> …" (these ask once before starting), or from the Runs
  room. Each run shows its steps ticking off, elapsed time, tokens and cost; Stop, Reply (same
  agent session, also while the run is still going: the reply stops it first; the next message can use another model, skills, plan-only or do-the-work, or another agent that gets the conversation so far as text; leaving plan-only in a project opens a fresh change with branches), Resume after a failure, Restart. A run that fails on opencode is retried once
  on Claude; a Claude run that hits its usage limit is retried once on opencode.
  The list can be dragged wider (the width is kept in the browser). Each run records who started it
  (`source`: you, schedule, review, script, check); **Clean up** deletes all automated runs, all finished runs or
  picked ones with their steps and run folders (`POST /api/runs/delete`, `scope` or `ids`, `dry_run` to
  count), never a run that is still going or belongs to an open project change. A stopped or finished run whose
  change holds nothing (no commits, no edits) is deleted too: that empty change is discarded with it.
  Workspaces and threads: `GET /api/runs/workspaces` lists workspaces (projects, folders, automated) with their conversations, `POST`/`DELETE` it with `{"path"}` adds or removes a folder; `GET /api/runs/sessions/{run_id}` returns one conversation's runs, oldest first.
  **Find a past session** (above the list) searches every run's prompt, answer, error and agent text, and
  groups a run with its replies and resumes (`GET /api/runs/sessions?q=`); a result opens the session's
  newest run, where Reply continues it. A finished run also shows the shell line that continues it in a
  terminal (`terminal_command`; none for local or Ollama runs, or when the run's folder is gone).
  **Context panel** (Settings → Runs, off by default; browser key `nova.runContext`): beside the thread, or folded
  above it on a narrow page with the share in its title. How full the agent's context window is (Claude reports the
  window; opencode's local models have a known one; Codex and Cursor report nothing), the bar red from 80%; tokens
  in and out ("33.6M, of which 23.9M read from cache", counted from each model call, subagents' too), cost, and an estimate of what filled it. It counts only what
  came after the agent's last compaction (a note in the thread marks it), and while a Claude run still works it
  uses the window an earlier run on that model reported (`GET /api/runs/{id}/context`).
  **Show the messages** (Claude): the messages in the agent's context, read from its own session file, only those
  after the last compaction, each with its size, largest first or one in full on request
  (`GET /api/runs/{id}/transcript`, the newest 2000).
  **Compact now** (Context panel, Claude conversations; `POST /api/runs/{id}/compact`) resumes the session with `/compact`, so the agent summarises the conversation and drops the details; it cannot be undone and is refused while the run works. Typing `/compact` as a reply does the same. On a project conversation whose change is merged or discarded it is not offered: the next message starts a fresh session there, and the panel says its size is that of the last one.
  **Go back to before a message** (Claude conversations, also Claude Code on a local model): each of your messages but the first has a Go back
  button. The message and the later ones are greyed until you send or Cancel; the next message then continues
  the session as it was after the earlier answer, as a new session (`POST /api/runs/{id}/reply` on the earlier run
  with `"back": true`; the runner uses Claude Code's `--resume-session-at` with `--fork-session`, kept in
  `runs.resume_at`). The greyed messages stay in the thread, marked, and are left out of the Context panel and of
  any text handover. Files stay as they are. Not offered while the conversation runs, right after a Compact, or on
  opencode, Codex and Cursor sessions; on a merged or discarded change the kept messages go to the fresh session
  as text. A reply to an earlier run without `back` joins the end of the conversation, and Resume, Restart and
  Compact refuse a run that is not the newest. The two Claude Code options are not in its `--help` (tested on
  2.1.353): if a later version drops them, the message ends with an error and nothing is lost.
  **Conversation tabs** (Settings → Runs, off by default; `nova.runTabs`): the conversations you opened stay as
  tabs above the thread (above it at phone width too), and a dot marks one that finished since you last looked
  (never an automated one). A conversation can be pinned to the top of its workspace or hidden in a folded
  group; both are kept in the browser.
  Attach text, images or PDFs to a new run, or to a reply or resume in a conversation (Attach
  files, drop them on the form or the conversation, or paste an image; 10 MB each, 10 per message). They are kept in `~/.local/share/nova/uploads/`; small text is
  put in the prompt, the rest is named by path, and a PDF also gets its text from `pdftotext`
  (poppler) so a model that can't read PDFs still has it. The runner deletes them once no run
  needs them: 14 days after the last run that used them ended, or a day after an upload that
  never made it into a run (removing a file from the form, or Cancel, deletes it at once).
  When a conversation is passed on as text (another agent, or after its project change was merged),
  the files of its earlier messages are named by path too.
- **Projects** (Runs room, Projects tab). A project is several git repos that form one system (say
  a CLI, the API it reports to and a web app), with a few lines on how they fit together. A repo
  folder that does not exist yet is created when you save the project, as a git repo with one empty
  commit. A run
  on a project gets a fresh worktree of each repo on the branch `nova/<run-id>`, in
  `~/.local/share/nova/projects/`, plus a `CLAUDE.md`/`AGENTS.md` describing the parts. After the
  agent finishes, NOVA commits anything left over and runs each repo's test command. The run page
  shows the change per repo (commits, files, diff, tests); **Merge all** fast-forwards every base
  branch or none of them, **Discard** throws the change away.
  **Diff review** (Settings → Runs, off by default; `nova.runReview`): the change file by file with line
  numbers, and what each message alone changed (the runner records each repo's commits per run;
  `GET /api/changes/{id}/diff?repo=&run=`). A message that rebased onto or merged the base branch shows only
  its own changes. Comments on lines are kept in the browser, also through folding a file, until they go to
  the agent with the next message. "Work in place" (and every plan-only
  run) uses your own checkouts instead, with no branches.
- **Memory**. The memory facts every agent uses, with full-text search, a character budget and
  a user model: `/api/memory/*`, and the `memory_*` tools in NOVA's MCP server (`bin/nova-mcp.py`).
- **Schedules**. The chores (memory pass every 6 h, health-check and
  skill-lifecycle on Mondays, dream on the 1st) and your own timed runs, in a Schedules tab in
  the Runs room: next run, last run, Run now, Pause, Delete, and a form for a new one (cron or a
  date and time). NOVA's runner also queues the self-improvement reviews the Claude Code session
  hook asks for (at most 1 an hour, 3 a day).
- **Skills**. Every skill (yours, archived, quarantined, plugins) with a security scan that
  runs before anything is written: filters, a skill's text and findings, Activate / Make inactive /
  Archive / Restore / Delete / Trust, drafts to approve or reject, plugins on/off, "scan all". Agents
  write skills through NOVA's `skill_*` tools, so the scan always runs.
- **Bundled skills** (`config/skills/`; `uv run nova skills` lists them, `uv run nova skills install [--update]` installs
  the missing ones through the security scan, and the installer runs it). Skills you have are never replaced
  without `--update`, and none is ever deleted.
  - `memory-observe`, `memory-consolidate`, `memory-sync`: the memory pass, session consolidation, the weekly catch-up.
  - `health-check`, `skill-lifecycle`, `dream`: the Monday audits and the monthly maintenance pass (the chores).
  - `self-improvement-review`: what the review queue's runs follow.
  - `schedule-task`, `runs-db-inspect`, `search-history`, `new-skill`, `spot-patterns`: schedules, run history, past chats, new skills.
  - `prune-memory-facts`, `memory-budget-verify`, `backup`: memory budget and the backup to a drive.
  - `home-control`, `kitchen-meals`: installed only with their module (`nova module add` installs the skill).
- **Terminals** (with [herdr](https://herdr.dev), a terminal workspace for AI coding agents; optional). "What are my
  agents doing?" says what each agent in herdr is doing (idle, working, waiting for you, done). "Read my
  terminal" (or "read the nova terminal", "… exactly") reads a pane out, summarised by the local model only; the
  text is data and is never acted on. "Tell the agent in nova to run the tests" reads your words back and sends
  them with herdr after your yes, never to an agent that is waiting for you. "Ask Claude to … in nova" starts a
  new Claude in its own tab in that project (under `[terminal] projects`, default `~/projects`) after your yes.
  Works by voice too. `uv run nova preflight` says whether NOVA can reach herdr.
- **Home** (an optional module: `[home] enabled`, `uv run nova module add|remove home`). Home Assistant through NOVA with safety rules (what can be
  controlled, locks/alarms/garage doors need `confirm`, blocked services, one device per call) and
  an action log: Tuya switches, cameras (still picture, live view, privacy, pan/tilt), and the
  `/api/home/*` API the agents' `home_*` tools call. The weather (`/api/home/weather`): HA's weather entity now
  and its daily forecast for today and the next two days, as an Overview card and the `read` subject `weather`. NOVA talks to HA at the address you set with a
  fresh request each time, so there is no held connection to lose.
- **Connections**, at the top of the Overview: every connection orbits NOVA's reactor in 3D
  (brains closest, agent tools furthest), with a one-line verdict and a named list that is the keyboard
  and screen-reader twin of the scene. The live state of everything NOVA depends on:
  Ollama, Claude Code (login, usage limit), opencode, NOVA's runner, headroom, Home Assistant, Tuya's cloud, the vault and index, Jev (from its logs), and the
  MCP servers agents use (started as Claude Code starts them). `GET /api/connections` (`?fresh=1`).
- **Kitchen** (an optional module: `[kitchen] enabled`, `uv run nova module add|remove kitchen`). Monsieur Cuisine recipes inside NOVA: search the public Lidl/Tecpal catalogue, open a
  recipe, read reviews, keep favorites, edit your own recipes, plan the week and build a shopping
  list. The Runs page suggests meals too.
- **Preflight and drill.** Live checks with a latency budget, and proof that a turn stayed on
  this machine.

## Kitchen

NOVA Kitchen brings Monsieur Cuisine Smart (MC3.0) recipes into NOVA. Public search, recipes and reviews
need no login; favorites and your own recipes use your Lidl session.

- **On the Runs page** the prompt box suggests meals. Try "what can I cook with chicken and rice in 30
  minutes" and pick a recipe from the answer.
- **In the chat box** a meal request ("co na obiad?", "dinner ideas") does not go to the local model,
  which has no recipe tools: it proposes a run with the `kitchen-meals` skill, which you start with one
  click. Start the message with `chat:` to ask the local chat anyway.
- **The Kitchen room** has tabs for search, favorites, my recipes (an editor), the planner and the
  shopping list.
- **Login** is manual: run `nova kitchen login` on the NOVA machine. It opens a real browser, you log in to
  Lidl yourself, and NOVA keeps only the session cookies. No password is stored. Session files live
  under `~/.local/share/nova/kitchen` (files 0600, folders 0700); the browser profile is
  `kitchen/profile`, not the spec's `browser-profile`. `nova kitchen status` shows the state.
  `nova kitchen discover` records a scrubbed HAR (cookies, tokens and personal data removed) while you
  browse. `nova kitchen capture` is not a HAR: it makes up to 6 read-only calls 1.5 s apart and writes
  each answer as a scrubbed JSON fixture under `tests/fixtures/kitchen/captured/`. Both are for finding
  out what Lidl changed.
- **Pacing** keeps NOVA polite: one read per second, one write per 3 seconds, and a call that would
  wait more than 10 seconds fails with 429. Answers are cached: filters and options 7 days, a recipe
  1 day, reviews 1 hour, a search 10 minutes.
- **Images** go through NOVA's image proxy (`/api/kitchen/v1/img?u=...`), which only fetches from an
  allowlist of Tecpal and Google Cloud Storage hosts and refuses everything else with 400. The Tecpal
  CDN does not send its intermediate certificate, so the Sectigo DV R36 intermediate is bundled
  (`src/nova/kitchen_certs/`) and trusted only for that connection.
- **The planner and the shopping list are NOVA-local.** They are not synced to Lidl.
- **Writes to Lidl** (favorites, your recipes) happen only on an explicit action of yours. Publish,
  submit for review, delete and restore ask first; saving a draft and the favorite heart act on the
  click. Agents can add favorites through the `kitchen_favorite_add` tool.
- **Agent tools** (`bin/nova-mcp.py`) answer searches and favorites with one compact line per recipe, no
  pictures; `kitchen_cards` then returns the picture snippets for the ids the agent picks.
  `kitchen_search` takes `source: "official"` to leave out community recipes.
- **API for a phone app:** everything is under `/api/kitchen/v1`. A phone reaches it through the LAN
  listener, behind NOVA's login (see `[remote]`).
- **Config:** the `[kitchen]` block in `nova.toml` (`enabled`, `language`, `device`).
- **Attribution:** the Tecpal client, the login and the device programs are ported from pgreda's
  Unofficial-Monsieur-Cuisine-MCP (Apache-2.0); see `NOTICE`.

## Requirements

- Linux (tested on Fedora 45, Ubuntu 26.04, Debian 13 and Arch Linux), or Windows 11 through WSL 2 with systemd
  (tested with the `FedoraLinux-45` image; see [Windows (WSL)](../README.md#windows-wsl)). macOS is not supported yet.
- `git`, `uv` and Node.js with `npm` (Fedora: `sudo dnf install git uv nodejs-npm curl`; Debian or Ubuntu:
  `sudo apt install git curl npm`, plus uv from https://docs.astral.sh/uv/; Arch: `sudo pacman -S git uv nodejs npm curl`).
- Optional: Ollama (a local model), Home Assistant, an agent CLI (Claude Code, opencode 2, Cursor, Codex).
  opencode must be version 2 (npm `@opencode/cli`); opencode 1 (`opencode-ai`) cannot run NOVA's runs or load its plugin.
  `scripts/install.sh` installs opencode 2, and offers to replace an opencode 1 it finds (`--agents opencode` says yes).
  Whatever is not set up shows as `off` in preflight, with how to add it.

## Install

```bash
git clone https://github.com/Arthus1/ai-nova.git nova
cd nova
scripts/install.sh
```

The installer asks a few questions, each with a default: where your notes are (an Obsidian vault, a new starter
folder, or none), a local model through Ollama, which coding agents to install, and whether services should start
NOVA at boot. It ends with `uv run nova preflight`. Run it again any time: it skips what is done and keeps what you
set in `~/.config/nova/nova.toml`. `scripts/install.sh --yes` takes every default; the top of the script lists the
flags. Logging in to an agent is yours to do.

Without the installer:

```bash
uv python install 3.13                                  # if uv finds no Python 3.13
uv sync
npm --prefix ui install && npm --prefix ui run build
mkdir -p ~/.config/nova && cp config/nova.example.toml ~/.config/nova/nova.toml
uv run nova serve                                       # http://127.0.0.1:4700
uv run nova runner                                      # in a second terminal: runs agent jobs
```

## First run

Open http://127.0.0.1:4700. Press `/` to type a question, Enter to send, Esc to stop an answer.
`uv run nova preflight` makes real calls against the running core and exits 1 on any failure. A check that
says `off` is not a failure: that part is not configured (no notes folder, no Ollama, no Home Assistant, ...) and
the line says how to turn it on. "Done" means preflight passes.

## Configuration

Settings live in `~/.config/nova/nova.toml`; every key is documented in
[`config/nova.example.toml`](../config/nova.example.toml). NOVA's data (index, conversations, runs, memory, token)
is under `~/.local/share/nova/`. Your notes are read only.

## Agents

Runs execute through NOVA's own runner (`uv run nova runner`) on Claude Code, opencode 2 (any provider it is set up
for), Cursor or Codex, or on a local model. An opencode run is `opencode run --standalone`, so each run gets its own
opencode server with the run's environment instead of the shared background one; `uv run nova agents install opencode`
puts NOVA's plugin in `~/.config/opencode/plugins/nova/index.ts` (the brain context, the skills-folder gate and the
command check, which also covers an automation that would run a shell command or a script later). Pick a backend and model per run, or pin one for the whole machine
with `[runs] pin = "<backend>"` in `nova.toml`: every run and chore then goes to it, with no fallback. Agents
reach NOVA's memory, skills, Home, Kitchen and player through the MCP server `bin/nova-mcp.py`, registered with
every installed agent by `uv run nova agents install mcp` (`uv run nova agents status` shows where it is set up).
An agent in a run has no question tool, since nobody is watching live: when a decision is hard to undo, it stops and asks at the end of its final message, and your reply continues the conversation.
A run is stopped after 30 minutes without any step, its own or a subagent's (`[runs] timeout_minutes`), and after 3 hours
however busy it is (`max_minutes`); Resume continues it. Claude Code's own limit, which stops background subagents 10 minutes
after the main agent's last turn, is switched off in runs. NOVA shows the steps of Claude's subagents only, not those of opencode, Cursor or Codex.

## Security notes

- NOVA listens on 127.0.0.1 only, and 127.0.0.1 needs no login.
- Using it from the LAN is opt-in (`[remote]`): HTTPS with a certificate NOVA makes, and a password you set with
  `uv run nova password`. Everything on the LAN listener except the login page requires a session.
- Agents and hooks call NOVA with a token (`X-Nova-Token`), made on the first start in
  `~/.local/share/nova/secret`. The token stays off command lines, which endpoint monitoring records: NOVA's own
  programs set the header themselves, and shell callers pass the header file NOVA keeps next to the token
  (`curl -H @"$HOME/.local/share/nova/token-header"`). The skill scan warns (`token_on_command_line`) when a skill
  writes the token's value into a command.
- Every outbound HTTP call goes through one gate with a registered reason. `uv run nova drill` runs one turn
  and lists every connection it opened and what needs the network.
- Skills are scanned before anything is written, and agents write them only through NOVA's `skill_*` tools.
- The command check in your coding agents' hooks (Jev `gate`) decides a few commands by fixed rules before Jev
  sees them. A raw SQL write to NOVA's live `runs.db`, `memory.db` or `nova.db` is refused. The rule reads the
  whole command rather than parsing it, so loops, `bash -c`, `xargs`, comments and quoting do not hide anything:
  a command that uses `sqlite3` (the program or Python's module), names one of those files (by its path with `~`,
  `$HOME` or `$NOVA_DATA_DIR`, or relative to any folder the command may be in: the hook's, the home folder, or a
  `cd` / `pushd` target) and shows any sign of a write (a write statement, a `PRAGMA` that sets a value, a dot-command such as
  `.import` or `.restore`, SQL from a redirect or a pipe) is refused, and so is any step that writes a live file whole (`.backup`,
  `.output`, `.log`, `.open --new`, `writefile()` or `>` into it). Reading needs `-readonly` among the options of every `sqlite3` call (or a
  `file:…?mode=ro` name) and nothing that reaches outside the database (`.shell`, `.output |…`, `writefile()`,
  `load_extension()`); without it, a read that mentions a write word is refused too. A live name anywhere in a
  command that writes is enough, so copy a live file in a command of its own. A `.backup` out of a live file and a
  scratch copy elsewhere go to Jev. A command too large to resolve (over 100 KB, 128 `cd`s, 512 database names, or
  too many folder and name pairs to try)
  is refused when it shows any sign of a write. A name in a variable or a
  glob, or a script the command runs, is not seen: it is a guard against mistakes, not a sandbox.
  Let through: one plain `git push`, and `gh release create` for a
  tag already on the remote (`--verify-tag`), to the current folder's own repo, with no attached files and notes
  from one `.md` file under `/tmp` or, from inside a git repo or a temp folder, a relative path.
- Voice: the microphone is read only while Voice is on, text without the wake phrase is dropped, and audio
  stays in memory.

## Commands

| Command | What it does |
|---|---|
| `uv run nova serve` | Run the core and serve the UI on 127.0.0.1:4700 |
| `uv run nova runner` | Run agent jobs started in NOVA |
| `uv run nova password` | Set the password for using NOVA from the LAN |
| `uv run nova tls` | Make or renew the LAN certificate; shows where NOVA's CA file is |
| `uv run nova index` | Rebuild the index and print counts |
| `uv run nova skills [install [--update] [names]]` | List NOVA's bundled skills, or install the missing ones through the security scan |
| `uv run nova preflight` | Real calls against the running core; exits 1 on any failure |
| `uv run nova drill` | One turn, every connection it opened, and what needs the network |
| `scripts/install-service.sh` | Write systemd user units for the core and the runner (does not enable them) |
| `scripts/install.sh --wsl-keepalive yes --wsl-voice yes --wsl-mic-hold yes` | On WSL: the Windows Startup keep-alive, Voice through WSLg, the microphone hold (each is asked when not given) |

## Development

```bash
uv sync && npm --prefix ui install
uv run pytest -q            # Python tests
npm --prefix ui test        # UI tests
scripts/dev.sh              # core with reload + Vite dev server on :5173
```

Tests use fakes and a throwaway HOME. See [CONTRIBUTING.md](../CONTRIBUTING.md).

## License

GPL-3.0-or-later. Copyright NOVA contributors. See [LICENSE](../LICENSE). Kitchen includes code ported from an
Apache-2.0 project; see `NOTICE`.
