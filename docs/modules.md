# Adding a module to NOVA

Home (Home Assistant) and Kitchen (Monsieur Cuisine) are NOVA's optional modules. This page is for developers who
want to add another one: what a module is, the rules it must keep, and every place in the code that has to know
about it. Kitchen is the best example to copy: it is the most self-contained.

For the user's side (`nova module add|remove`, the installer questions) see the
[README](../README.md#modules-add-what-you-use); for the rest of the system see [architecture.md](architecture.md).

## What a module is

A module is one outside system NOVA can work with, plus everything NOVA shows or does because of it: its API
routes, a room in the page, tools for the agents, voice and chat commands, health checks, a skill. The core
(notes, chat, memory, agents, voice, player) works the same with or without it.

A module keeps four promises:

1. **Off means invisible and inert.** With `[<name>] enabled = false` there are no routes, no room, no agent
   tools, no command acts on it, no probe touches it, and nothing scheduled runs for it. A request to it gets the
   normal "unknown route" answer (as a second layer, the router also refuses when the module is off, like
   Kitchen's "Kitchen is switched off"); a command for it says how to add the module and changes nothing.
2. **On by default for existing installs.** An absent key means on, so upgrading NOVA never switches anything off.
   The installer asks new users, with **no** as the default.
3. **Removable and undoable.** `nova module remove <name>` moves the module's own data files into
   `<data_dir>/backups/module-<name>-<time>/` (never deletes them) and archives its skill; `nova module add <name>`
   puts the newest backup back. Shared data (the vault, `memory.db`, `nova.db`, the conversations) is never
   touched; that includes a module's own tables in `nova.db` (Kitchen's cache, plan and shopping list), which
   stay where they are.
4. **The core's rules apply inside it.** Every outbound call goes through `nova.net.Outbound` with a registered
   reason; anything that changes something in the world asks first; tests use a fake, never the real service;
   the module's text that reaches the agents is data, never instructions.

## The parts of a module (Kitchen as the example)

| Part | Kitchen | Yours |
|---|---|---|
| Client for the outside system | `kitchen.py`, `kitchenhttp.py`, `kitchenauth.py` | `<name>.py` |
| API router | `kitchenapi.py`, under `/api/kitchen/v1` | `<name>api.py`, under `/api/<name>/` |
| Data files | `cfg.kitchen_dir`; tables in `nova.db` (`store.py`) | a `Config` property under `cfg.data_dir` |
| Settings | `[kitchen]` in `nova.toml`: `enabled`, `language`, `device` | `[<name>]`: `enabled` plus your own keys |
| Room in the page | `ui/src/components/KitchenRoom.tsx` and its `lib/` | `ui/src/components/<Name>Room.tsx` |
| Agent tools | `kitchen_*` in `bin/nova-mcp.py` (they call the API) | `<name>_*` |
| Commands | kind `meal` in `commands.py` / `chat.py` | a kind, only if voice or chat should act on it |
| Health checks | `kitchen_checks` in `preflight.py` | `<name>_checks` |
| Skill | `config/skills/kitchen-meals/` | `config/skills/<skill>/`, if agents need instructions |
| Fake for tests | `FakeTecpal` in `tests/kitchen_fakes.py` | `tests/<name>_fakes.py` |

## Checklist: every place that names a module

Modules are wired by name; there is no plugin loader. Adding one means touching each of these. `grep -rn
kitchen_enabled src bin` and `grep -rn "'kitchen'" ui/src` find the existing spots.

**Configuration** (`src/nova/config.py`, `config/nova.example.toml`)
- [ ] `<name>_enabled: bool = True` on `Config`, read from `[<name>] enabled` in `load_config`, next to your other
  keys. Expect a real TOML boolean: `load_config` reads it with `bool()`, so a string like `"false"` would count
  as on (`nova module` refuses such a value, nothing else does). Check your other keys' values there.
- [ ] A `Config` property for each data file or folder the module owns. Tables go in `nova.db` as a new schema
  step in `store.py`; they are not moved on removal.
- [ ] A commented `[<name>]` section in `config/nova.example.toml`: one line on what it is, `# enabled = true`, the
  `nova module add|remove <name>` hint, and every other key with its default.

**The switch itself** (`src/nova/modules.py`, `src/nova/cli.py`)
- [ ] Add the name to `NAMES`, a next step to `NEXT` ("Log in on the … page"), and its files to `_files()`.
- [ ] Add it to the `choices` of `nova module` in `cli.py`, and update the help text and the docstrings of both
  files, which name Home and Kitchen. A module that needs its own command (like `nova kitchen login`) adds a
  subcommand there.

**API** (`src/nova/api.py`)
- [ ] Mount the router only when on: `if cfg.<name>_enabled: app.include_router(<name>api.router(...))`.
- [ ] Add it to `"modules"` in the `/api/brain` answer, which is how the page learns what is on.

**Outbound calls** (`src/nova/net.py`)
- [ ] Register a reason per kind of call in `REASONS` (`"<name>.read": "…"`), and make every request through the
  `Outbound` the router is given.
- [ ] A reason used only in the background (never by a chat turn or a command) also goes in `NOT_THE_TURN` in
  `preflight.py`, or the "turn stayed local" check can fail; never add one that a turn uses.

**Agent tools** (`bin/nova-mcp.py`)
- [ ] Add the `<name>_*` tools to `TOOLS`; they call NOVA's API, never the outside system.
- [ ] Add the name to the tuple in `_tools()` so the tools disappear when the module is off.
- [ ] Add it to the tool families in `_OPENCODE_TOOL` in `src/nova/agentstream.py`, so a run's steps show your
  tools by name.

**The page** (`ui/src/`)
- [ ] `lib/modules.ts`: the field in `Modules`, `ALL_MODULES`, and `roomOn()`.
- [ ] `components/Sidebar.tsx`: the room in `Room` and in the room list (label and icon).
- [ ] `App.tsx`: render the room; any link into it (like Kitchen's `#kitchen/…`) must check the module is on.

**Commands** (`src/nova/commands.py`, `src/nova/chat.py`), only if chat or voice should act on it
- [ ] A kind in `KINDS`, how it is sorted (a fixed phrase in `fixed()`, a line in the sorter's choices), and how it
  is carried out. With the module off, answer "The <Name> module is not installed. Add it with: uv run nova module
  add <name>" and change nothing, like the `home` kind does; a kind that is only a route (like `meal`) should
  fall back to chat.
- [ ] Anything that changes something goes through `_ask_first` and waits for a yes.

**Health** (`src/nova/preflight.py`, `src/nova/connections.py`)
- [ ] `<name>_checks`: with the module off, return `Check(…, "off", module_off("<name>"))`; on, try it for real.
- [ ] An async `_<name>_probe` (like `_kitchen_probe`) that returns the off checks without calling anything when the
  module is off, called from the main list of checks in `preflight.py`.
- [ ] A probe in `Connections.probes()` only when on, so the Overview lists it only then.

**Skill** (`config/skills/`, `src/nova/bundled.py`)
- [ ] If agents need instructions, add a generic skill and map it in `bundled.MODULE_OF` (`"<skill>": "<name>"`):
  `nova skills install` then installs it only when the module is on, `nova module add` installs it, and
  `nova module remove` archives it.

**Installer** (`scripts/install.sh`; `install_config.py` is generic and needs nothing)
- [ ] A `--<name> yes|no` flag, the name in the `for module in …` loop, and a one-line question with what it needs
  ("Needs a … account"). Default no; a value the user already set is never flipped.

**Scheduled work** (`src/nova/schedules.py`)
- [ ] A new chore is seeded only when its skill is installed (`seed_chores`), and a module's skill is installed
  only when the module is on (`MODULE_OF`), so a fresh install with the module off never gets the chore. But a
  chore that already exists is kept: if your module adds one, pause it in `nova module remove` (and resume it in
  `add`), or the promise "nothing scheduled runs for it" breaks. Home and Kitchen have no chores today.

**Docs**
- [ ] The module's paragraph under "Modules: add what you use" in the README, an entry in `docs/features.md`, the
  installer bullet in the README, and a line in the Modules section of `docs/architecture.md`.

## Tests

Copy the shape of `tests/test_modules.py` and the Kitchen tests:

- Config: key absent means on, `enabled = false` is read; `nova module` refuses a non-boolean `enabled`.
- With the module off: its routes are not in `create_app()`'s routes, `/api/brain` says off, the MCP tool list has
  no `<name>_*` tool, a command answers "not installed" and calls nothing, preflight says `off`, the Overview
  leaves it out. With it on, the existing behaviour is unchanged.
- `nova module remove <name> --yes` on a temp HOME moves exactly your files into a backup and keeps the rest of
  `nova.toml` byte for byte; `add` restores them; no TTY and no `--yes` refuses; the service restart is faked.
- The page: extend `ui/src/lib/modules.test.ts` (the room is hidden when off, a link to it opens the Overview).
- Everything against a fake of the outside system. Tests never reach the real service, never use your real
  `~/.claude` or `~/.config`, and never run `systemctl`.

Run `uv run pytest -q`, `npm --prefix ui test` and `npm --prefix ui run build`; then, against a running NOVA,
`uv run nova preflight`.
