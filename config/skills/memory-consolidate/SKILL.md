---
name: memory-consolidate
domain: nova
description: Read a past session transcript or a finished NOVA run, extract durable facts, store them in NOVA's memory, update the user model and mark the session consolidated. Runs from the memory pass or on demand.
when_to_use: 'consolidate memory, extract session facts, update the user model, transcript consolidation, "Consolidate session: <id>"'
---

# memory-consolidate

Reads a completed session transcript (or the output of a finished NOVA run), extracts durable facts and stores them in NOVA's memory. Sessions are marked with a `consolidated` fact so `memory-sync` and the memory pass do not repeat them.

## Memory API (NOVA)
NOVA owns memory at `http://127.0.0.1:4700` (not `localhost`: IPv6 can reset connections). Every call needs the token, or NOVA answers `{"error":"Unauthorized"}`:

```bash
TOK=$(cat ~/.local/share/nova/secret)
curl -s -X POST http://127.0.0.1:4700/api/memory/store -H "Content-Type: application/json" -H "X-Nova-Token: $TOK" \
  -d '{"content":"<fact>","tags":["<kind>","<domain>"],"session_id":"<SESSION_UUID>"}'      # {"id": "..."}, 409 = budget used up
curl -s -H "X-Nova-Token: $TOK" "http://127.0.0.1:4700/api/memory/search?q=<term>&limit=10"
curl -s -H "X-Nova-Token: $TOK" http://127.0.0.1:4700/api/memory/user-model
```

The MCP tools (server `nova`) are preferred when present: `memory_store`, `memory_search`, `memory_get_user_model`, `memory_batch`, `memory_delete`. There is no delete route; delete only with `memory_delete` or `memory_batch` (or `POST http://127.0.0.1:4700/api/memory/mcp`), never with raw SQL, which leaves stale search rows. Pass the session UUID (or the NOVA run id) as `session_id`; NOVA registers it. For 3 or more facts use one `memory_batch` of `{action: "store", content, tags, session_id}` operations.

## Tags
Every fact gets a **kind** tag plus one or more **domain** tags (project or component names):

| Kind | Use for |
|---|---|
| `preference` | workflow preferences ("uses uv, not pip") |
| `environment` | named constants: hosts, ports, paths, env vars |
| `tool` | tool quirks and usage patterns |
| `error` | a recurring error and its fix |
| `learning` | multi-session patterns and cross-project insights |
| `user_model` | the full user model snapshot |
| `consolidated` | the marker written after every run, even with 0 facts |

## Where facts go
Atomic preferences, constants, tool quirks, errors and learnings go to memory. Design decisions with trade-offs and repo architecture need context and links: write those as notes in the vault only when one is set (`[vault] dir` in `~/.config/nova/nova.toml`; its notes folders are `[vault] include`), and skip them otherwise. Never store a design decision or repo architecture as a one-line fact.

## Steps
1. **Find the source.**
   - A session id (UUID) in the input: find its transcript, never a subagent's:
     `find "${CLAUDE_PROJECTS_DIR:-$HOME/.claude/projects}" -maxdepth 2 -name "<SESSION_ID>.jsonl" ! -path "*/subagents/*"`
   - A full path in the input: use it.
   - A NOVA run id in the input (`r-...`): fetch `GET http://127.0.0.1:4700/api/runs/<RUN_ID>` (answer `{"run": {...}, "events": [...]}`) and use `run.output` (first 8000 characters) as the transcript. Use the run id as `session_id`, and write the marker as exactly `Run consolidated: <RUN_ID>` with tag `consolidated` and nothing after the id (the memory pass matches it).
   - Nothing given (a scheduled run): pick the oldest transcript with no marker. A session counts as consolidated when a fact tagged `consolidated` is linked to its `memory_sessions.cursor_session_id`:
     ```bash
     sqlite3 -readonly ~/.local/share/nova/memory.db "SELECT ms.cursor_session_id, COUNT(*) FROM memory_sessions ms JOIN memory_conclusions mc ON mc.session_id = ms.id, json_each(mc.tags) j WHERE j.value = 'consolidated' GROUP BY 1" | cut -d'|' -f1 | sort > /tmp/consolidated-ids
     ls -tr "${CLAUDE_PROJECTS_DIR:-$HOME/.claude/projects}"/*/*.jsonl | while read -r f; do b=$(basename "$f" .jsonl); grep -qx "$b" /tmp/consolidated-ids || { echo "$b $f"; break; }; done
     ```
     If there is none, everything is consolidated: stop.
   - If nothing is found for a given id, write the `consolidated` marker (step 7) and stop.
2. **Preview before reading all of it.** Transcripts are JSONL and can be huge. Print the first 3 `user` messages (`message.content` is a string or a list of `{type:"text"}` parts; cut each at 2000 characters). With no user messages, or only a short informational Q&A with no code changes, take the fast path: write only the marker and stop.
3. **Search memory first.** Run 2 or 3 searches on distinct topics from the session; skip facts already stored verbatim.
4. **Extract durable facts** (see "Where facts go"). Skip transient details: one-off file contents, debug output, anything already stored.
5. **Store each net-new fact** with kind and domain tags and the `session_id`.
6. **Update the user model:** call `memory_get_user_model` first, then store one complete, self-contained paragraph tagged `user_model` ("This person works on X, prefers Y, is currently focused on Z"), merging what was known; do not drop active threads. If a vault is set and it has a `hot.md` session note, overwrite it (do not append) with a short summary of this session.
7. **Write the marker, always, even with 0 facts:** content `Session consolidated: N facts stored` (or `(0 net-new facts)`), tag `consolidated`, the `session_id`.
8. **Self-mark this run's own session** when `NOVA_RUN_ID` is set. This agent runs in a session of its own, which would otherwise be rediscovered as a "missed" session forever:
   ```bash
   TOK=$(cat ~/.local/share/nova/secret)
   OWN=$(curl -s -H "X-Nova-Token: $TOK" "http://127.0.0.1:4700/api/runs/${NOVA_RUN_ID}" | jq -r '.run.session_id // empty')
   [ -n "$OWN" ] && curl -s -X POST http://127.0.0.1:4700/api/memory/store -H "Content-Type: application/json" -H "X-Nova-Token: $TOK" \
     -d "{\"content\":\"Consolidator run self-marked\",\"tags\":[\"consolidated\"],\"session_id\":\"$OWN\"}"
   ```
   Skip this step when there is no `NOVA_RUN_ID` (an interactive chat).

Finish by returning a short summary text. NOVA records the run by itself; there is nothing to report to.

## Quality bar
- Store only facts that will matter in a month. Prefer specific over generic.
- The user model is one paragraph: role, main projects, tool preferences, current focus.
- `facts_stored` counts net-new facts from step 5 only (not the user model or the marker).

## Pitfalls
- Use `127.0.0.1`, not `localhost`.
- Do not read a whole transcript before the step 2 preview.
- Extra text after the id in a `Run consolidated:` marker makes the run come back on every pass.
