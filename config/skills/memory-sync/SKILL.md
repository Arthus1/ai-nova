---
name: memory-sync
domain: nova
description: Weekly catch-up sweep. Finds Claude Code sessions that nothing consolidated and runs memory-consolidate on them, after marking sessions started by NOVA's own routines as done.
when_to_use: sync memory, catch up on missed sessions, weekly memory sweep, backfill unconsolidated transcripts
---

# memory-sync

A safety net that finds sessions the memory pass or `memory-consolidate` missed, then hands each genuine one to `memory-consolidate`. There is no end-of-session hook by design, so some uncovered sessions are always expected.

A session is **missed** when its transcript exists under `~/.claude/projects/*/*.jsonl` (not a subagent's) and no fact tagged `consolidated` is linked to its session id in `memory.db`. Detection uses SQL, not search (search by UUID is unreliable).

Most "missed" sessions are not conversations: every consolidation run starts a session of its own. Step 1 clears those without an LLM call so the limit of 50 sessions per run goes to real conversations.

## Steps

### 0. Skip if it ran recently
Running this repeatedly starts up to 50 consolidations each time. Check NOVA's runs for another `memory-sync` run in the last 4 hours:

```bash
sqlite3 -readonly ~/.local/share/nova/nova.db "SELECT count(*) FROM runs WHERE skill LIKE '%memory-sync%' AND id != '${NOVA_RUN_ID:-}' AND started_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-4 hours')"
```
If the count is above 0, say "skipped: another memory-sync run started within 4 hours" and stop. Start no consolidation.

### 1. List missed sessions and clear the noise
```bash
TOK=$(cat ~/.local/share/nova/secret)
sqlite3 -readonly ~/.local/share/nova/memory.db "SELECT DISTINCT ms.cursor_session_id FROM memory_sessions ms JOIN memory_conclusions mc ON mc.session_id = ms.id, json_each(mc.tags) j WHERE j.value = 'consolidated'" | sort > /tmp/consolidated-ids
ls -tr "${CLAUDE_PROJECTS_DIR:-$HOME/.claude/projects}"/*/*.jsonl | grep -v /subagents/ | while read -r f; do
  id=$(basename "$f" .jsonl); grep -qx "$id" /tmp/consolidated-ids || echo "$id $f"; done
```
For each missed session read the first user message of its transcript (`jq -r 'select(.type=="user" or .role=="user") | .message.content // .content' <file> | head -c 2000`, taking the first). It is **routine noise** when it contains `Observe transcript:`, `Run scheduled routine:`, `Consolidate session:` or `you are a task decomposer`. Mark each noise session directly:

```bash
curl -s -X POST http://127.0.0.1:4700/api/memory/store -H "Content-Type: application/json" -H "X-Nova-Token: $TOK" \
  -d '{"content":"Auto-marked: session started by a routine, not a conversation","tags":["consolidated"],"session_id":"<UUID>"}'
```
If a call fails, leave that session unmarked: the next run retries it. Take the **genuine** sessions (the rest), oldest first, at most **50**; the remainder waits for the next weekly run. Report `total missed / cleared / genuine / deferred`.

### 2. Consolidate each genuine session
Run the full `memory-consolidate` procedure for each one, with the transcript path as input (or `Consolidate session: <UUID>` for a subagent). Do not inline a shorter extraction: the full procedure applies the dedup, the quality bar and the markers consistently.

### 3. Report
Say how many sessions were consolidated, how many noise sessions were cleared and how many were deferred.

## Notes
- `memory-observe` stores only high-confidence atomic facts; `memory-sync` leads to the full `memory-consolidate` pass.
- A session with 0 durable facts is still marked `consolidated`, so it is never reprocessed.
- Do not trigger `memory-sync` by hand to "help" a backlog: each run starts up to 50 new consolidations, and step 0 skips repeats within 4 hours anyway.
