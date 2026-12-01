# Contributing to NOVA

## Set up

```bash
uv sync
npm --prefix ui install
```

Python 3.13 (`uv python install 3.13` if uv finds none), Node.js with `npm`, `git`. `scripts/dev.sh` starts the
core with reload and the Vite dev server on :5173.

## Tests

```bash
uv run pytest -q
npm --prefix ui test
npm --prefix ui run build
```

"Done" means `uv run nova preflight` passes against the running core. Parts you have not set up report `off`, which
is not a failure.

Rules that matter for tests:

- Fakes only. Tests never call real Home Assistant, Tuya, Lidl or Tecpal, agents, `mpv`, `herdr`, YouTube, or the
  microphone and speakers. Each has a fake in `tests/` (`FakeHA`, `FakeTecpal`, `fake_agent.py`, `fake_mpv.py`,
  `fake_herdr.py`, `fake_listener.py`, ...).
- Tests run with HOME in a throwaway folder (`tests/conftest.py`). Never read or write your real `~/.claude`,
  `~/.config` or vault, and never run a command that changes system state, even to prove it is gone.
- Every outbound HTTP call goes through `nova.net.Outbound` with a registered reason.
- No personal data in the tree: use `/home/user`, `Alex`, `nova-host` and the documentation address ranges
  (`192.0.2.0/24`, `198.51.100.0/24`). `tests/test_clean.py` checks this.

## Adding a module

A new optional integration (like Home or Kitchen) follows [docs/modules.md](docs/modules.md): the rules a module
keeps, and a checklist of every place in the code that has to know about it.

## Commits

A plain imperative subject ("Fix the retry after a usage limit"), then the reason in the body: what was wrong or
what is needed, not a list of files. Keep a change surgical: no drive-by refactors.

## License

NOVA is GPL-3.0-or-later. By contributing you agree that your contribution is licensed under it.
