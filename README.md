# NOVA

[![Release](https://img.shields.io/github/v/release/Arthus1/ai-nova)](https://github.com/Arthus1/ai-nova/releases)
[![License: GPL-3.0](https://img.shields.io/badge/license-GPL--3.0-blue)](LICENSE)
[![Python 3.13](https://img.shields.io/badge/python-3.13-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Linux](https://img.shields.io/badge/runs%20on-Linux-FCC624?logo=linux&logoColor=black)](#install-step-by-step)
[![Windows (WSL)](https://img.shields.io/badge/runs%20on-Windows%20%28WSL%29-0078D4?logo=windows&logoColor=white)](#windows-wsl)
[![Local LLM: Ollama](https://img.shields.io/badge/local%20LLM-Ollama-black?logo=ollama&logoColor=white)](https://ollama.com)
[![Works with Obsidian](https://img.shields.io/badge/works%20with-Obsidian-7C3AED?logo=obsidian&logoColor=white)](https://obsidian.md)

**A private AI assistant that lives on your own computer: Linux, or Windows 11 through WSL.** NOVA turns your notes into a 3D brain you can fly
through, answers questions from them in a few seconds on a local model, and tells you exactly which note every
answer came from. It remembers what you tell it, runs coding agents for you (Claude Code, opencode, Cursor,
Codex), and keeps their skills and scheduled chores in one place. Talk to it hands-free ("hey NOVA, turn off the
living room lamp"), and add only the modules you want: a Home Assistant smart home, Monsieur Cuisine recipes.
Nothing leaves your machine unless you choose a cloud model.

![Asking NOVA a question: it finds the note, answers on a local model in a few seconds and lists the source](docs/images/demo.gif)

## What it can do

**Answers from your own notes, with sources.** Point NOVA at a folder of Markdown notes (an Obsidian vault works
as is). Ask in plain words; the answer is one to three sentences, lists the notes it used, and the camera flies
to them. It says so when your notes don't cover something, instead of guessing.

![Your notes as a 3D graph: repos, tools, decisions and errors, linked the way your notes link them](docs/images/brain-graph.png)

**A memory that every agent shares.** Say "remember that the backup runs at night" and it is stored, searchable,
and available to every agent NOVA runs. It understands what you mean: "remember this song" keeps the title that is
playing, "remember that" keeps its last answer, and it reads back exactly what it saved. Too little to keep ("remember
playlist") gets a question, not a junk fact.

**Hands-free voice.** Switch Voice on and say "hey NOVA" from across the room: ask about your notes, "turn on the
kitchen lights", "play some lofi music", "remember this song", "what's on my backlog". Speech is recognised by Whisper
and answered by a Piper voice, both running on your own computer; anything said without "hey NOVA" is thrown away at
once, the audio never leaves memory, and nothing is recorded while Voice is off (except the optional WSL microphone hold, see [Windows (WSL)](#windows-wsl)). Locks and alarms are not switched by
voice unless you allow it. Voice is built in (English); turn it on in Settings. If it misses you from where you
sit, lower `[voice] sensitivity` (0.3 by default) in `nova.toml`; `uv run nova voice-diag` shows why it ignored you.

**Coding agents, run and watched for you.** Start a run on Claude Code, opencode (free models included), Cursor
or Codex, on one repo or a project of several. Watch each step, its tokens and cost, stop it, reply to it, or
merge its changes when the tests pass. See how full the agent's context is and compact it, go back to before an
earlier message, and review a project's changes line by line. Schedule runs with plain words like "every Monday at 9".

![The Runs page: workspaces with their conversations, and one conversation as a thread](docs/images/runs.png)

**Your terminals, by voice.** If you run your coding agents in [herdr](https://herdr.dev) (a terminal workspace
for AI coding agents), NOVA can see them: "what are my agents doing?", "read my terminal", "tell the agent in
nova to run the tests", "ask Claude to fix the flaky login test in nova". It reads back what it will send and
waits for your yes; it never types into an agent that is waiting for you, and what a terminal shows is only
summarised by the local model, never acted on or sent anywhere.

**Skills with a security scan.** Every skill your agents use, in one list, scanned before anything is written.

![Skills: status, source and the scan verdict](docs/images/skills.png)

**An overview of everything it depends on.** One page shows whether your model, agents, notes and smart home
answer, what your runs cost, and how the machine is doing. Put the cards in your own order: drag one by the grip
in its corner (or use "Arrange cards" and the arrows); the order is kept in your browser.

![The Overview: connections, the weather, runs and the machine](docs/images/overview.png)

**And more:** every conversation kept with its sources and timings (the list resizes like the runs', and **Clean up**
deletes the ones preflight's checks left behind, all of them, or the ones you pick), a music and video player, a
Backlog in your notes, and twelve colour themes.

![Conversations, each answer with its sources](docs/images/conversations.png)
![Themes](docs/images/themes.png)

## Talking to NOVA: examples

Type in the chat box, or switch Voice on and start with "hey NOVA". The same sentence does the same thing both
ways.

**Switch a light.** NOVA names the device it found and waits for your yes, so a misheard word never switches the
wrong thing:

```text
You:  Hey NOVA, turn off the TV lights.
NOVA: Turn off TV Lights (light.tv_lights). Go ahead?
You:  Yes.
NOVA: Done: TV Lights is off.
```

**Keep a playlist and play it again.** NOVA searches YouTube, plays the top result on this computer, and can keep
what is playing in its memory, with its link:

```text
You:  Hey NOVA, play some indie rock.
NOVA: Playing: Indie Rock Mix 2025.
You:  Hey NOVA, remember this playlist for Sunday mornings.
NOVA: Saved: "Indie Rock Mix 2025" (playing on 2026-12-01): for Sunday mornings. https://www.youtube.com/watch?v=…
        … a few days later …
You:  Hey NOVA, play my saved playlist.
NOVA: Playing from memory: Indie Rock Mix 2025.
You:  Stop.
You:  Hey NOVA, play it again.
NOVA: Playing: Indie Rock Mix 2025.          (the same item, no new search)
```

With several saved playlists, "play my saved indie playlist" picks the one that matches; if more than one does,
NOVA reads you the names instead of guessing.

**Drive your coding agents** (with [herdr](https://herdr.dev)). NOVA checks on them and passes your words on,
never its own:

```text
You:  Hey NOVA, what are my agents doing?
NOVA: 2 agents. Claude in nova is working. opencode in webapp is waiting for you.
You:  Hey NOVA, tell the agent in nova to run the tests.
NOVA: Tell Claude in nova: run the tests. Go ahead?
You:  Yes.
NOVA: Sent. Claude in nova is working.
You:  Hey NOVA, ask Claude to fix the flaky login test in webapp.
NOVA: Start a new Claude in ~/projects/webapp: fix the flaky login test. Go ahead?
```

**Ask your notes.** The answer comes from your own files and says which ones:

```text
You:  When does the backup run?
NOVA: Every night at 2 am, to the USB drive.
      Sources: Tools/backup.md, Daily Notes/2026-11-20.md   · 2.1 s on qwen3.5:9b
```

## Run a coding agent

A run is one task for one coding agent, started and watched by NOVA. Open the **Runs** room and press **New run**
(or type the task in the chat box and press `Ctrl+Enter`):

1. **What should the agent do?** Plain words, as you would ask a colleague: "add a CSV export to the reports page
   and a test for it". Attach screenshots, logs or PDFs if they help, and pick skills to use if you like.
2. **Where.** *A folder* (any folder, `~/projects` by default): the agent works right there. *A project*: several
   repos changed together, each in a fresh copy (see below).
3. **Mode.** *Do the work*, or *Only plan, change nothing* for a plan to read first.
4. **Backend and model.** Claude Code, opencode (free models included), Cursor, Codex or a local model, or
   *Automatic*: opencode when it is installed, else Claude (a reply stays with the agent that owns the session); with Jev, easy tasks go to a free model and hard ones to Claude.

You can also start one from the chat or by voice ("start a run: fix the failing date test in nova"), or as a
schedule ("every Monday at 9"); both are read back and wait for your yes.

While it runs, the run page shows every step the agent takes, the model, tokens, cost and time. A subagent's steps (Claude) sit
under the step that started it, and its whole report stays on the page. **Stop** ends it;
**Reply to this run** continues the same agent session ("also update the docs"); the reply bar can pick another model, or
another agent, for the next message (another agent gets the conversation so far as text, not its session); a failed or stopped run can be resumed (when it
got an agent session) or restarted from scratch. On *Automatic*, an opencode run that fails or returns nothing is
retried once on Claude, and a Claude run that hits its usage limit is retried once on opencode. Two runs go at the same time (`[runs] max_parallel`); the rest wait their turn.

**Your list, your way.** The left side lists **workspaces**: each folder or project that runs happened in.
A workspace only groups conversations. A folder workspace is a place on disk the agent works straight in; a
project workspace is a [project](#projects-one-change-across-several-repos), where the agent works on its own
branches and you merge or discard the result (unless you tick *Work in place* or only plan). The page says so
too (**What is a workspace?**).
Under each workspace are its conversations, newest first. Fold a workspace to hide its list; the page
remembers which ones are folded. A conversation is a run with all its replies and resumes. Open one and the
whole conversation shows as one thread, oldest message first, opened at the latest message. The message box
at the bottom continues it. Its button reads Resume when the last run failed or was stopped. Restart from
scratch starts a new conversation instead. The **+** next to a workspace starts a new chat in that folder or
project. **Add workspace** at the bottom adds a folder before anything ran there; an added folder that is
still empty can be removed. Runs that NOVA started on its own (scheduled chores, reviews, the memory pass,
preflight checks) sit in their own workspace, **Automated**, folded by default. Those runs, and the replies,
resumes and restarts of them, carry a tag: *scheduled* (a chore or your schedule), *review*, *script* (the
memory pass) or *preflight* (its own checks). Drag the line between the list and the open conversation to
resize (titles then wrap to three lines); double-click it to reset. **Clean up** deletes all automated runs,
all finished runs, or the conversations you pick, after asking; a run that is still going, or whose project
change is still open, is never deleted (a change with nothing in it, no commits and no edits, is discarded
with its run).

**Finding an old session.** Each workspace shows its newest 50 conversations. **Find a past session** searches
all of them: the prompts, the answers, the errors and what the agent wrote. A result opens the whole
conversation. A finished conversation offers the command that continues it in a terminal, under **Or continue
it in a terminal**: `cd <folder> && claude --resume <id>`, or opencode's `--session`, Cursor's `--resume`,
`codex resume`, with a Copy button.

### Inside a conversation

Three extras for longer work, each switched on under **Settings → Runs** (off by default, kept in your browser):

- **Context panel.** Beside the thread: how full the agent's context window is (the bar turns red from 80%), the
  tokens and cost, and an estimate of what filled it. For Claude, **Show the messages** lists what is in the
  agent's context, each message with its size, and **Compact now** has the agent summarise the conversation and
  drop the details, after asking (it cannot be undone). On a project conversation whose change is merged or
  discarded there is nothing to compact: the next message starts a fresh session, and the panel says so.
- **Conversation tabs.** The conversations you opened stay as tabs above the thread, and a dot marks one that
  finished since you last looked. Pin a conversation to the top of its workspace, or hide it in a folded group.
- **Diff review** (project runs): the changes file by file with line numbers, what each message alone changed,
  and comments on lines that go to the agent with your next message.

![The Runs page with conversation tabs, a pinned conversation and the Context panel beside a Claude conversation](docs/images/runs.png)

**Go back to before a message** (Claude Code conversations, always on). Each of your messages but the first has a
small arrow. Click it, and that message and all later ones are greyed out; your next message continues from
before it, and the agent no longer remembers the greyed ones. They stay in the thread, readable. Files stay as
they are: going back changes the conversation, not the work on disk. Cancel undoes the choice until you send.
It is not offered while the agent works, or right after a Compact (go back to before the Compact instead).

![Going back: the later messages greyed out, and the agent's answer continuing from before them](docs/images/go-back.png)

### Projects: one change across several repos

Many tasks touch more than one repo: a command-line tool, the API it reports to and the web page that shows the
results. A **project** (Runs room, **Projects** tab) names those repos, and for each one a role, a base branch and,
optionally, a test command and a setup command; plus a few lines on how the parts fit together, which the agent
reads first.

A run on a project never touches your own checkouts:

```text
 your repos (main)            fresh copy per repo on branch nova/<run>        you decide
 ───────────────────          ────────────────────────────────────────        ───────────────────────
 ~/projects/cli      ──┐      cli/      setup → agent works → commit → tests   Merge all: every base
 ~/projects/api      ──┼──►   api/      setup → agent works → commit → tests ─► branch moves forward,
 ~/projects/web      ──┘      web/      setup → agent works → commit → tests   or none of them
                              + CLAUDE.md / AGENTS.md: the project and its rules  Discard: all thrown away
```

When the agent is done, NOVA commits anything it left uncommitted and runs each repo's tests. The run page then
shows the change per repo: commits, files, the diff and the test result. **Merge all** fast-forwards every changed
repo's base branch, or none of them if one cannot move (failed tests ask "Merge anyway?"; a base branch that moved
on meanwhile asks you to reply "rebase onto main and fix conflicts" first). **Discard** deletes the copies and the
branches. Tick *Work in place* to skip the copies and let the agent change your checkouts directly (planning-only
runs always do). With the diff review on, each message's own changes can be read file by file, and a comment on a
line goes to the agent with your next message ("rename this", "this breaks on an empty list").

![The diff review: one message's changes in a project, file by file, with a comment on a line](docs/images/diff-review.png)

![A finished project run: the agent's steps, a commit and passing tests in each of three repos, then Merge all or Discard](docs/images/project-run.png)

## How it works

```text
 voice ("hey NOVA …") ─┐   Whisper, on this computer
 chat box ─────────────┼─► 1. fixed phrases      "stop", "play it again", "remember that …"   (no model)
 phone (opt-in, HTTPS) ┘   2. Jev, if you add it  one typed question, ~0.3 s (optional, see below)
                           3. the local model     sorts what is left, through Ollama
                                   │
        ┌───────────┬──────────────┼──────────────┬─────────────┬──────────────┐
     your notes   memory        player          Home         Kitchen       agent runs
     (answers)    (facts)    (mpv + yt-dlp)  (Home Assist.)  (Lidl MC)    (nova-runner, herdr)
```

- **The local model does the thinking.** A question is answered by a model in [Ollama](https://ollama.com) on your
  machine (`qwen3.5:9b` by default; any installed model can be picked in the page) from the few note passages
  that cover it. The same model sorts a sentence into a command when no fixed phrase matched. Speech is heard by
  Whisper and spoken by Piper, both local too.
- **The cloud is your choice.** You can switch the answering brain to Claude (through your Claude Code login);
  the page then marks it "in the cloud". Agent runs use the agent you pick.
- **Anything that changes something asks first** (a device, a run, a schedule), and every outside connection
  goes through one gate with a stated reason.

NOVA itself is two background services: `nova` (the page, the API, voice and the player) and `nova-runner`
(agent runs and scheduled chores). Coding agents reach the same memory, devices and skills through NOVA's MCP
server (`uv run nova agents install mcp` registers it with each agent you have). The details are in [docs/architecture.md](docs/architecture.md).

### Optional: Jev, a faster decision layer

[Jev](https://typesafe.ai) (TypeSafe) answers small typed questions, such as "which of these commands is this
sentence?", in about 0.3 seconds. It is not a chat model and never writes text; it picks from the options NOVA
gives it, and NOVA's code decides what happens. NOVA works fully without it. With a key, it makes things quicker
and steadier:

- **Commands are understood faster and more reliably.** Jev sorts the chat or voice sentence (the sentence only,
  with keys, emails and phone numbers masked, never your notes or history). If it does not answer within 2 seconds, the local
  model sorts as before.
- **Agent runs start in the right place.** On Automatic, Jev judges how hard a task is: easy work goes to a free
  opencode model, hard work to Claude.
- **Runs are watched.** Every few minutes Jev checks each running agent: is it waiting for you, stuck, or out of
  its depth? The answer shows on the run page and the Runs badge.
- **Your coding agents get it too** (`uv run nova agents install`): the memory facts that matter for each message,
  a second opinion before a risky shell command (a few are decided by fixed rules first: a raw SQL write to
  NOVA's live databases is always refused, and an ordinary `git push` or a release for an already pushed tag is
  let through), a gate on which facts the memory pass keeps, and `jevq`, a
  command line for quick decisions ("find the Sign in button in this page snapshot").

To add it, put `TYPESAFE_API_KEY=…` in `~/.config/nova/nova.env` (mode 0600) and set
`env_file = "~/.config/nova/nova.env"` under `[jev]` in `nova.toml`. Each use (`commands`, `lanes`, `supervise` in `[jev]`; the agent hooks are set up with `nova agents`) can be `on`, `shadow` (decide and log,
but change nothing, to compare first) or `off`, with a daily cap. Jev fails open: no key, no network or a slow
answer simply means NOVA carries on as it would without it. `uv run nova preflight` shows whether it answers.

## Modules: add what you use

The core (notes, chat, memory, agents, voice, player) is always there. Two modules are optional: the installer asks
about each one, and you can add or remove them at any time. A module that is off leaves no menu item, no agent
tools and no commands behind.

**Home Assistant.** Connect NOVA to your [Home Assistant](https://www.home-assistant.io) with an address and a
token, and your lights, plugs, radiators, blinds and scenes appear as one-click tiles, with power use where a plug
measures it. Say or type "turn off the TV lights" or "set the bathroom radiator to 21": NOVA names the device it found and
switches it after your yes. Your agents get the same devices through NOVA's tools. Safety rules come first: locks,
alarms and garage doors are flagged as security-sensitive and refused by voice unless you allow it, some services
are blocked outright, one device changes per request, and every action is in the activity log. Cameras show a still picture or a live view, with privacy mode and pan/tilt.
The weather from Home Assistant's forecast (today and the next two days) is a card on the Overview, and you can
ask "what's the weather", "will it rain tomorrow" or "how cold is it outside": the answer is built from the forecast's numbers.

![The Home room: your Home Assistant devices as tiles, and every action NOVA took](docs/images/home.png)

**Kitchen.** Monsieur Cuisine (Lidl) recipes inside NOVA: search the catalogue, keep favourites, edit your own
recipes, plan the week and get a shopping list. Ask "what should I cook tonight?" and an agent suggests real recipes
from the catalogue, never made-up ones. Favourites and your own recipes need your Lidl login.

```bash
uv run nova module                    # what is on, and what data each module has
uv run nova module add home           # switch it on (and bring back its saved settings)
uv run nova module remove kitchen     # switch it off; its settings and login move to a backup folder
```

The full list of features is in [docs/features.md](docs/features.md).

## Install, step by step

NOVA runs on Linux. It is tested on Fedora 45, Ubuntu 26.04, Debian 13 and Arch Linux, and on Windows 11 through WSL (see
[Windows (WSL)](#windows-wsl) below); other distributions work if they have the same tools.

**1. Install the basics.** Open a terminal and run:

```bash
sudo dnf install git uv nodejs-npm curl
```

(On Debian or Ubuntu: `sudo apt install git curl npm`, then install uv from https://docs.astral.sh/uv/. On Arch:
`sudo pacman -S git uv nodejs npm curl`.)

Voice also needs `ffmpeg` and PipeWire's `pw-record` and `pw-play`; the player needs `mpv` and `yt-dlp`. All are
optional, and `uv run nova preflight` names what is missing. On Fedora: `sudo dnf install ffmpeg-free pipewire-utils mpv yt-dlp`
(Debian or Ubuntu: `ffmpeg pipewire-bin mpv yt-dlp`; Arch: `ffmpeg pipewire-audio mpv yt-dlp`).

**2. Download NOVA.**

```bash
git clone https://github.com/Arthus1/ai-nova.git nova
cd nova
```

**3. Run the installer.**

```bash
scripts/install.sh
```

It explains every choice and suggests a default; press Enter to take it. It asks about:

- **Your notes.** Use an existing Obsidian vault, let NOVA create a starter notes folder for you, or skip it.
- **A local model.** NOVA can install [Ollama](https://ollama.com) and download a model that fits your memory.
  This is what lets NOVA answer without the cloud.
- **Coding agents.** Which of Claude Code, opencode, Cursor and Codex to install. Logging in to them is yours to
  do; the installer prints how. opencode has free models that need no account. NOVA needs opencode 2: an
  opencode 1 it finds is offered a replacement (`--agents opencode` says yes). It then offers to connect them to
  NOVA (`uv run nova agents install`): NOVA's MCP server, which gives every agent your memory, skills, devices,
  Kitchen and player, plus NOVA's hooks. Only `uv run nova agents install mcp` adds just the server.
- **Starting with your computer.** NOVA runs as two small background services, so it is there whenever you open it.
- **Modules.** Whether to add Home Assistant and Kitchen (both off unless you say yes). You can change your mind later.
- **NOVA's own skills.** The memory pass, health check, skill lifecycle, dream, self-improvement review and more are
  installed with a security scan; skills you already have are kept (`uv run nova skills` lists them).

The whole installation takes about 5 to 15 minutes, most of it downloading the model.

**4. Open NOVA.** Go to **http://127.0.0.1:4700** in your browser. Press `/` and ask something about your notes.

**5. Check everything works.** In the `nova` folder run:

```bash
uv run nova preflight
```

It tries every part for real and prints `pass`, `warn`, `fail` or `off` for each. `off` simply means a part you
have not set up (no smart home, say), with one line on how to add it. You're done when nothing says `fail`.

**Later:** run `scripts/install.sh` again any time to add a model, notes or an agent; it skips what is already
done and never overwrites your settings. Settings live in `~/.config/nova/nova.toml` (every option is explained
in [config/nova.example.toml](config/nova.example.toml)); NOVA's own data is in `~/.local/share/nova/`.
Add or remove the Home and Kitchen modules later with `uv run nova module add|remove home|kitchen` (`uv run nova module`
lists them); removing moves their data into a backup folder and adding restores it.

### Windows (WSL)

NOVA is tested on Windows 11 with WSL 2 and the official `FedoraLinux-45` image (`wsl --install FedoraLinux-45`).
The distro needs systemd. It is on by default in that image; otherwise put `[boot]` and `systemd=true` in
`/etc/wsl.conf` and run `wsl --shutdown` (the installer checks it). Install inside the distro with the Fedora
lines above; that image has no `gawk`, so add it to the basics line. NOVA is at **http://127.0.0.1:4700** from
your Windows browser too.

- **Keep-alive.** WSL stops the distro, and NOVA with it, about 15 seconds after the last terminal closes. The
  installer offers a shortcut in your Startup folder that holds one session open
  (`conhost.exe --headless wsl.exe -d <distro> --exec sleep infinity`); it is made only after a yes
  (`--wsl-keepalive yes`), never by `--yes` alone. `wsl --shutdown` ends it too: run the
  shortcut again, or sign in again. Preflight warns when nothing holds the distro.
- **Voice.** WSL has no sound card. The installer can install PipeWire and bridge it to WSLg's audio
  (`scripts/wsl/50-wslg.conf`). WSLg can make its audio socket a minute or more after the distro starts; a
  drop-in (`scripts/wsl/pipewire-wait-wslg.conf`) keeps PipeWire retrying until then instead of giving up.
- **The microphone.** WSLg's microphone goes silent the first time a recording is closed (switching Voice off and
  on, or `nova preflight`), and only `wsl --shutdown` brings it back; NOVA then shows "The microphone delivers
  silence". The optional `wslg-mic-hold` service keeps one recording open so that never happens. The cost: Windows
  shows the microphone as in use whenever the distro runs, also while Voice is off. What it records is thrown
  away. After installing it, run `wsl --shutdown` once and start the distro again so the microphone starts clean.
- **Smaller notes.** NOVA picks the model by the WSL VM's memory, which is half of the host's by default; raise
  `memory=` in `%UserProfile%\.wslconfig` for a bigger one. Answers run on the CPU. Fedora's `ollama` package pulls
  about 6 GB of ROCm libraries that WSL does not use. Not tested: a sign-out and sign-in with the keep-alive.

The order that works. In PowerShell:

```powershell
wsl --install FedoraLinux-45
wsl -d FedoraLinux-45
```

Then inside the distro:

```bash
sudo dnf install git uv nodejs-npm curl gawk ffmpeg-free
git clone https://github.com/Arthus1/ai-nova.git nova && cd nova
scripts/install.sh --wsl-keepalive yes --wsl-voice yes --wsl-mic-hold yes
```

Back in PowerShell, run `wsl --shutdown`, then start the distro (or the keep-alive shortcut) again, and run
`uv run nova preflight` in the `nova` folder.

<details>
<summary>Installing without the installer</summary>

```bash
uv python install 3.13
uv sync
npm --prefix ui install && npm --prefix ui run build
mkdir -p ~/.config/nova && cp config/nova.example.toml ~/.config/nova/nova.toml   # then set [vault] dir
uv run nova serve      # NOVA at http://127.0.0.1:4700
uv run nova runner     # in a second terminal: runs agent jobs
uv run nova agents install mcp   # gives your coding agents NOVA's tools (MCP server `nova`)
```

`scripts/install-service.sh` writes the systemd user services for both.
</details>

## Private by design

- NOVA listens on your own computer only (127.0.0.1). Using it from your phone on the home network is opt-in,
  over HTTPS with a password (`uv run nova password`).
- Your notes are only read, never changed.
- Every connection NOVA makes to the internet goes through one gate with a stated reason.
  `uv run nova drill` shows exactly what a question touched.
- The microphone is used only while Voice is switched on (except the optional WSL microphone hold, see [Windows (WSL)](#windows-wsl): the device is in use, nothing is kept), and audio never leaves memory.

## Help and contributing

Something not working? Run `uv run nova preflight` and look at the lines that are not `pass`; each one says what
to do. Questions go in [Discussions](https://github.com/Arthus1/ai-nova/discussions), bugs in
[Issues](https://github.com/Arthus1/ai-nova/issues). Ideas and fixes are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md)
and the [code of conduct](CODE_OF_CONDUCT.md). Found a security problem? Report it privately, as
[SECURITY.md](SECURITY.md) explains.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE). The Monsieur Cuisine client includes code ported from an Apache-2.0
project; see [NOTICE](NOTICE).
