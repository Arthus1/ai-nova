---
name: runs-db-inspect
domain: nova
description: Read-only inspection of agent runs (NOVA's run history). Use when asked to inspect, list, filter or debug agent runs and their events.
when_to_use: list recent runs, why did a run fail, which runs are stuck, show a run's timeline, runs by skill or backend
---

# Runs inspect

Read-only inspection of NOVA's agent runs. Never write to the database.

## Steps

1. Prefer NOVA's API for one run or a recent list:
   - `curl -s -H "X-Nova-Token: $(cat ~/.local/share/nova/secret)" http://127.0.0.1:4700/api/runs` lists recent runs (status, backend, model, skill, cost, Jev `alerts` when Jev is installed).
   - `curl -s -H "X-Nova-Token: $(cat ~/.local/share/nova/secret)" http://127.0.0.1:4700/api/runs/<id>` answers `{run, events}`; the events are the timeline: `text`, `tool_start`, `tool_end`, `turn`, `note` (fallbacks, decisions, alerts).
2. For queries across many runs, open NOVA's database read-only: `sqlite3 "file:$HOME/.local/share/nova/nova.db?mode=ro"` (the data folder is `~/.local/share/nova` unless `nova.toml` moved it).
   - Recent: `SELECT id, status, backend, model, skill, started_at, round(cost_usd,3) FROM runs ORDER BY queued_at DESC LIMIT 20;`
   - Failures: `SELECT id, backend, fallback_from, substr(error,1,120) FROM runs WHERE status='error' ORDER BY queued_at DESC LIMIT 20;`
   - Stuck: `SELECT id, status, started_at, runner_pid FROM runs WHERE status IN ('running','cancelling');` then check the runner: `systemctl --user status nova-runner` and `curl -s -H "X-Nova-Token: $(cat ~/.local/share/nova/secret)" http://127.0.0.1:4700/api/runner`.
   - One run's timeline: `SELECT seq, kind, substr(data,1,160) FROM run_events WHERE run_id='<id>' ORDER BY seq;`
   - Run files (prompt, stderr): `~/.local/share/nova/runs/<id>/`
3. Do not dump whole `prompt` or `output` blobs into the chat unless needed.
4. To act on a run (stop, reply, restart), use NOVA's Runs page or its API (`POST http://127.0.0.1:4700/api/runs/<id>/stop`), never SQL.
