---
name: memory-budget-verify
domain: nova
description: Verify NOVA's memory budget (how many characters of facts may be stored) when memory_store fails with a "budget" or 409 error, or when asked to check the memory budget. Prevents deleting real facts to fix a false budget alarm.
when_to_use: check memory budget, memory store failing, budget exhausted, memory full, 409 from memory_store
---

# Memory budget verify

NOVA owns memory (`memory.db` in NOVA's data folder, `~/.local/share/nova` by default). The budget is NOVA's setting `[memory] budget_chars` in `~/.config/nova/nova.toml` (default **600000**). Facts tagged `consolidated` or `user_model` do not count against it.

## Steps

1. **The configured budget and the live use:**
   ```bash
   curl -s http://127.0.0.1:4700/api/overview | jq '.memory'
   ```
   The answer is `{"facts": N, "budget_used": N, "budget": N}`: facts that count, characters used, characters allowed. No `budget_chars` line in `nova.toml` means 600000.
2. **Compare.** If `budget_used` is well below `budget`, the alarm is false: look for another cause (a 409 for a different reason, a stale NOVA process) and **do not delete anything**.
3. **If the budget really is used up,** prune with the `prune-memory-facts` skill (exact duplicates first). Delete facts only through the memory API (`memory_delete` or `memory_batch`), never with SQL.
4. **If the budget is set too low,** raise `budget_chars` in `nova.toml` and restart NOVA (`systemctl --user restart nova`), after checking that no run is active (`curl -s http://127.0.0.1:4700/api/runs`).
5. Do **not** bulk-delete facts before step 1 shows the budget is used up.
