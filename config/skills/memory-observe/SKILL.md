---
name: memory-observe
domain: nova
description: Fast, conservative extraction of high-confidence facts from one recent transcript into NOVA's memory. Run by the 6-hourly memory pass, or by hand with an `Observe transcript:` line.
when_to_use: 'the scheduled memory pass (the memory-observe chore), or a prompt that contains "Observe transcript: <path>". Not for manual use otherwise.'
---

# memory-observe

Lightweight fact extractor for one transcript. It is fast and conservative: store only facts you are highly confident about. (The scheduled chore normally runs NOVA's local memory agent, `[runs] local_agent`; this skill is the same job for an agent that is given a transcript.)

## Memory API
NOVA owns memory at `http://127.0.0.1:4700` (use the address, not `localhost`: IPv6 resolution can reset connections). Every call needs NOVA's token header; the MCP tools `memory_search`, `memory_store` and `memory_get_user_model` (server `nova`) do the same without curl.

```bash
T=$(cat ~/.local/share/nova/secret)
curl -s -H "X-Nova-Token: $T" "http://127.0.0.1:4700/api/memory/search?q=<term>&limit=5"
curl -s -H "X-Nova-Token: $T" http://127.0.0.1:4700/api/memory/user-model
curl -s -X POST http://127.0.0.1:4700/api/memory/store -H "X-Nova-Token: $T" \
  -H "Content-Type: application/json" -d '{"content":"<fact>","tags":["<tag>"]}'
```

## Input
The prompt contains `Observe transcript: <path>`. Use the path exactly as given. If there is no such line (for example a bare `/memory-observe` typed by hand), make no tool calls, reply `no transcript given` and stop. Never use an example path.

## Steps
1. **Read the transcript** at the given path. If it is not found, stop: there is nothing to observe.
2. **Scan only the last ~50 user-role lines.** Look only for atomic, high-confidence facts:
   - explicit preferences ("I prefer X", "always use Y")
   - confirmed tool or framework choices ("we decided to use X")
   - named constants (a server address, an env var name)
   - corrections of previously stored facts
3. **Check existing memory** for each candidate (`memory_search`) to avoid duplicates.
4. **Store each net-new, high-confidence fact** with `memory_store` (or the POST above) and a topic tag.
5. **If no fact qualifies, do nothing.** Do not log, do not store empty results.

## Quality bar
Ask: "Would I be confident this is still true and useful in 6 months?" If not, skip it. Skip all of:
- uncertain inferences
- conversational filler
- error traces and debug output
- facts already in memory verbatim
