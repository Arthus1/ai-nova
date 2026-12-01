# NOVA

**A private AI assistant that lives on your own computer.** NOVA turns your notes into a 3D brain you can fly
through, answers questions from them in a few seconds on a local model, and tells you exactly which note every
answer came from. It remembers what you tell it, runs coding agents for you (Claude Code, opencode, Cursor,
Codex), and keeps their skills and scheduled chores in one place. Talk to it hands-free ("hey NOVA, turn off the
living room lamp"), and add only the modules you want: a Home Assistant smart home, Monsieur Cuisine recipes.
Nothing leaves your machine unless you choose a cloud model.

![Ask NOVA a question: the answer, its sources and how long it took](docs/images/brain-answer.png)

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
once, the audio never leaves memory, and nothing is recorded while Voice is off. Locks and alarms are not switched by
voice unless you allow it. Voice is built in (English); turn it on in Settings.

**Coding agents, run and watched for you.** Start a run on Claude Code, opencode (free models included), Cursor
or Codex, on one repo or a project of several. Watch each step, its tokens and cost, stop it, reply to it, or
merge its changes when the tests pass. Schedule runs with plain words like "every Monday at 9".

![A finished agent run: every step, the model, tokens, and the answer](docs/images/runs.png)

**Skills with a security scan.** Every skill your agents use, in one list, scanned before anything is written.

![Skills: status, source and the scan verdict](docs/images/skills.png)

**An overview of everything it depends on.** One page shows whether your model, agents, notes and smart home
answer, what your runs cost, and how the machine is doing.

![The Overview: connections, runs and the machine](docs/images/overview.png)

**And more:** every conversation kept with its sources and timings, a music and video player, a Backlog in your
notes, and twelve colour themes.

![Conversations, each answer with its sources](docs/images/conversations.png)
![Themes](docs/images/themes.png)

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

NOVA runs on Linux. It is tested on Fedora 45; other distributions work if they have the same tools.

**1. Install the basics.** Open a terminal and run:

```bash
sudo dnf install git uv nodejs-npm curl
```

(On Debian or Ubuntu: `sudo apt install git curl npm`, then install uv from https://docs.astral.sh/uv/.)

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
  do; the installer prints how. opencode has free models that need no account.
- **Starting with your computer.** NOVA runs as two small background services, so it is there whenever you open it.
- **Modules.** Whether to add Home Assistant and Kitchen (both off unless you say yes). You can change your mind later.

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

<details>
<summary>Installing without the installer</summary>

```bash
uv python install 3.13
uv sync
npm --prefix ui install && npm --prefix ui run build
mkdir -p ~/.config/nova && cp config/nova.example.toml ~/.config/nova/nova.toml   # then set [vault] dir
uv run nova serve      # NOVA at http://127.0.0.1:4700
uv run nova runner     # in a second terminal: runs agent jobs
```

`scripts/install-service.sh` writes the systemd user services for both.
</details>

## Private by design

- NOVA listens on your own computer only (127.0.0.1). Using it from your phone on the home network is opt-in,
  over HTTPS with a password (`uv run nova password`).
- Your notes are only read, never changed.
- Every connection NOVA makes to the internet goes through one gate with a stated reason.
  `uv run nova drill` shows exactly what a question touched.
- The microphone is used only while Voice is switched on, and audio never leaves memory.

## Help and contributing

Something not working? Run `uv run nova preflight` and look at the lines that are not `pass`; each one says what
to do. Ideas and fixes are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

GPL-3.0-or-later. See [LICENSE](LICENSE). The Monsieur Cuisine client includes code ported from an Apache-2.0
project; see [NOTICE](NOTICE).
