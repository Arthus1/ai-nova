---
name: schedule-task
domain: nova
description: Schedule a skill or a prompt to run at a set time or on a recurring cron schedule with NOVA's scheduler (fired by nova-runner). Use to defer work to a future time, set up recurring automation, or register a one-off run.
when_to_use: schedule a task, run this later, remind me at, set up a cron job, schedule a skill, run every day, run weekly, run once at, defer execution, automate on a schedule
---

# schedule-task

NOVA owns the scheduled chores: the `nova-runner` service fires due schedules and queues each as a NOVA run. Schedules are listed in NOVA, Runs room, Schedules.

## Endpoint

`POST http://127.0.0.1:4700/api/schedules` with a JSON body (`Content-Type: application/json`).

| Field | Type | Required | Notes |
|---|---|---|---|
| `label` | string | no | Name shown in Schedules (defaults to the skill or the prompt) |
| `skill` | string | `skill` or `prompt` | A skill name that NOVA has indexed, e.g. `memory-consolidate` |
| `prompt` | string | `skill` or `prompt` | What the agent should do (with a skill: extra instructions) |
| `cron` | string | `cron` or `run_at` | 5-field cron in **local time**, e.g. `0 9 * * 1-5` |
| `run_at` | string | `cron` or `run_at` | Local date and time of a one-time run, e.g. `2026-12-01T09:00`; must be in the future |
| `backend` | string | no | `auto` (default: Jev picks where it starts, if installed), `claude`, `opencode`, `ollama`, `cursor`, `codex` (all are accepted unless `[runs] pin` fixes one) |
| `model` | string | no | e.g. `haiku`, `sonnet`; omit for the default |

## Workflow

1. Recurring means `cron`; once means `run_at`. Both are local time: no UTC conversion. Give exactly one of them.
2. Common crons: `0 9 * * 1-5` weekdays 09:00, `0 * * * *` hourly, `30 7 * * *` daily 07:30.
3. Create it:
   ```bash
   curl -s -X POST http://127.0.0.1:4700/api/schedules -H "X-Nova-Token: $(cat ~/.local/share/nova/secret)" \
     -H 'Content-Type: application/json' \
     -d '{"label":"...","skill":"...","cron":"0 9 * * 1-5"}'
   ```
4. HTTP 201 means created; the answer has `id` and `next_run_at`. Show the user the label and the next run. A 400 says what is wrong (unknown skill, bad cron, a time in the past).

## Managing schedules

```bash
T=$(cat ~/.local/share/nova/secret)
curl -s -H "X-Nova-Token: $T" http://127.0.0.1:4700/api/schedules                                    # {"schedules": [...]}
curl -s -X POST http://127.0.0.1:4700/api/schedules/<id>/pause -H "X-Nova-Token: $T"  -H 'Content-Type: application/json' -d '{}'
curl -s -X POST http://127.0.0.1:4700/api/schedules/<id>/resume -H "X-Nova-Token: $T" -H 'Content-Type: application/json' -d '{}'
curl -s -X POST http://127.0.0.1:4700/api/schedules/<id>/run -H "X-Nova-Token: $T"    -H 'Content-Type: application/json' -d '{}'
curl -s -X DELETE http://127.0.0.1:4700/api/schedules/<id> -H "X-Nova-Token: $T"
```

## Notes

- The runner checks schedules every 30 s, so a run starts within a minute of its time. `run` answers 409 when the runner is not up.
- A one-time schedule switches itself off after it fires.
- A run missed by more than 6 h (machine asleep or off) is skipped, not replayed; several missed runs of a cron schedule become one run.
- The built-in chores (memory-observe, health-check, skill-lifecycle, dream) cannot be deleted; pause them.
