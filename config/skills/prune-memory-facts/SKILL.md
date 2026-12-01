---
name: prune-memory-facts
domain: nova
description: Reclaim space in NOVA's memory by removing exact-duplicate facts and merging redundant or superseded ones with memory_batch. Use when memory usage is high, when asked to prune, dedupe or clean up old facts, or after memory_store fails with a budget error.
when_to_use: prune memory, prune old facts, dedupe memory, clean up memory, memory budget full, memory_store budget exceeded, free up memory space
disable-model-invocation: true
---

# prune-memory-facts

Reclaims budget headroom in NOVA's memory (the `memory_conclusions` table of `memory.db`, limited by `[memory] budget_chars`) by removing exact duplicates and merging redundant or superseded facts. It complements `memory-consolidate` (writes new facts) and `memory-sync` (finds missed sessions): this skill only removes or merges **existing** facts.

## Step 0: check the budget
```bash
bash ~/.claude/skills/prune-memory-facts/scripts/check-budget.sh
```
It reports `real_chars`, `budget_chars`, `used_pct`, `real_rows`, `exact_dup_groups`, `exact_dup_wasted_chars` and `db_path`. If `status: no_db`, NOVA's memory is not at the default path: check `~/.config/nova/nova.toml` or ask, then stop.

- **`used_pct` below 80%:** usage is healthy. Report the numbers and stop, unless the user asked for a deep pass anyway.
- **80% or more:** go on. Raising `[memory] budget_chars` in `nova.toml` is a valid alternative or complement; mention it if the user has not ruled it out.

## Step 1: exact duplicates (safe, mechanical)
```bash
bash ~/.claude/skills/prune-memory-facts/scripts/find-exact-duplicates.sh
```
One row per fact (id, created_at, content), sorted so duplicate groups are consecutive. In each group keep the row with the **earliest** `created_at` and delete the rest. The content is byte-identical, so no judgment is needed.

## Step 2: near-duplicate and superseded clusters (needs judgment)
Most reclaimable space is facts that restate one conclusion, or document a workaround for a bug that has since been fixed. Read full content, never guess from a search preview.
1. Pick 2 or 3 candidate topics: the tags with the most characters among real facts, or a topic the current conversation touched heavily.
2. Search each: `memory_search`, or `curl -s -H "X-Nova-Token: $(cat ~/.local/share/nova/secret)" "http://127.0.0.1:4700/api/memory/search?q=<topic>&limit=10"`.
3. For any cluster of 2 or more matches, read the **full** content of every one before deciding.
4. Merge only when the facts are genuinely redundant: the same conclusion twice, or a chain of "diagnosed, workaround, workaround, fixed" where only the fixed state is still actionable. Write one consolidated fact that keeps every detail a future session needs (root cause, fix location, useful numbers), then delete the originals.

## Guardrails
- Never delete a fact you have not read in full.
- Never delete facts about different topics just to hit a number: unrelated atomic facts across many projects are the healthy shape of this table.
- Never touch `consolidated` or `user_model` rows: they are bookkeeping, exempt from the budget, and managed by `memory-sync` and `memory-consolidate`.
- Prefer merge-and-summarize over blind delete. Small savings from a genuinely redundant cluster are a fine outcome.

## Executing the deletes: memory_batch
Use `memory_batch` (MCP tool, preferred) or `POST http://127.0.0.1:4700/api/memory/mcp` (JSON-RPC `tools/call`, token header) with every delete and the one merged store in a **single atomic call**:

```json
{"operations": [
  {"action": "delete", "id": "<id-1>"},
  {"action": "delete", "id": "<id-2>"},
  {"action": "store", "content": "<merged fact>", "tags": ["<kind>", "<domain>"]}
]}
```
A batch takes at most 50 operations. Never delete with SQL: it leaves stale search rows.

## Step 3: verify and report
Run `check-budget.sh` again and report before and after: real rows, real characters, used percent.

## Scripts
- `scripts/check-budget.sh`: current usage (Step 0 and Step 3).
- `scripts/find-exact-duplicates.sh`: byte-identical duplicate real facts (Step 1).

Both read the database read-only: `NOVA_MEMORY_DB` (default `~/.local/share/nova/memory.db`). The budget comes from `NOVA_MEMORY_BUDGET`, else NOVA's `/api/overview`, else 600000.
