# NOVA

**A private AI assistant that lives on your own computer.** NOVA turns your notes into a 3D brain you can fly
through, answers questions from them in a few seconds on a local model, and tells you exactly which note every
answer came from. It remembers what you tell it, runs coding agents for you (Claude Code, opencode, Cursor,
Codex), keeps their skills and scheduled chores in one place, and can switch on the lights through Home
Assistant. Nothing leaves your machine unless you choose a cloud model.

![Ask NOVA a question: the answer, its sources and how long it took](docs/images/brain-answer.png)

## What it can do

**Answers from your own notes, with sources.** Point NOVA at a folder of Markdown notes (an Obsidian vault works
as is). Ask in plain words; the answer is one to three sentences, lists the notes it used, and the camera flies
to them. It says so when your notes don't cover something, instead of guessing.

![Your notes as a 3D graph: repos, tools, decisions and errors, linked the way your notes link them](docs/images/brain-graph.png)

**A memory that every agent shares.** Say "remember that the backup runs at night" and it is stored, searchable,
and available to every agent NOVA runs.

**Coding agents, run and watched for you.** Start a run on Claude Code, opencode (free models included), Cursor
or Codex, on one repo or a project of several. Watch each step, its tokens and cost, stop it, reply to it, or
merge its changes when the tests pass. Schedule runs with plain words like "every Monday at 9".

![A finished agent run: every step, the model, tokens, and the answer](docs/images/runs.png)

**Skills with a security scan.** Every skill your agents use, in one list, scanned before anything is written.

![Skills: status, source and the scan verdict](docs/images/skills.png)

**An overview of everything it depends on.** One page shows whether your model, agents, notes and smart home
answer, what your runs cost, and how the machine is doing.

![The Overview: connections, runs and the machine](docs/images/overview.png)

**And more:** every conversation kept with its sources and timings, a smart-home room for Home Assistant (with
safety rules for locks and alarms), hands-free voice ("hey NOVA"), a music and video player, a Backlog in your
notes, Monsieur Cuisine meal plans, and twelve colour themes.

![Conversations, each answer with its sources](docs/images/conversations.png)
![Themes](docs/images/themes.png)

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
