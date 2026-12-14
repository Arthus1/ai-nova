---
name: dream
domain: nova
description: 'Full maintenance pass over NOVA and the agent setup: "run dream", "dream", "maintenance pass", "tidy up". Combines a memory audit, a notes-vault lint (when a vault is set), the skills health check and a review-queue check into one report.'
when_to_use: run dream, dream, maintenance pass, tidy up, full audit, weekly maintenance, memory and skills health
---

# Dream: one maintenance pass

One pass over the whole setup: memory, notes, skills, rules, hooks and the review queue. Run all phases in order and **change nothing without the user's approval**.

## When to run
- After building several skills in a session, or after a rename or reorganization.
- Monthly, as routine maintenance (NOVA's runner fires the `dream` chore on the 1st).
- When things feel off and you are not sure what is stale.

## Where things live
- **Memory** is NOVA's: API `http://127.0.0.1:4700/api/memory/search`, `/api/memory/store`, `/api/memory/user-model`; data `~/.local/share/nova/memory.db`.
- **Skills and plugins** are NOVA's: `GET /api/skills`, `GET /api/plugins`.
- Every NOVA call needs `-H @"$HOME/.local/share/nova/token-header"`. That file holds the token header, so the token never shows up in a command line (which process monitoring records); never put the token itself, or a `cat` of the token file, into a command.
- Shell commands that mention a skills folder may be checked by NOVA's write guard; follow the **Shell notes** of the `health-check` skill (no `python3` heredocs, no `find -exec`; use `jq`, `awk`, `sed -n` and Read).

## Phases

### 0.5 Memory audit
```bash
bash ~/.claude/skills/dream/scripts/memory-audit.sh
```
The script reads NOVA's memory read-only (API plus `sqlite3 -readonly` on `memory.db`). If NOVA is unreachable, say so and go on with the other phases. Turn the output into:

```
### Memory Health
- API: user model OK / EMPTY / UNREACHABLE, search OK / NO RESULTS
- User model age: X hours (OK, or STALE if over 48 h)
- Facts: N across M tags (N added in the last 7 days); session markers: N
- Top tags: [list]; flag any tag over 150 facts (markers are already left out)
- Sessions without facts: N/total (a high number is expected; flag only if no facts were added in the last 7 days, which means the memory pass is not running)
```

### 1. Notes lint (only when a vault is set)
If `[vault] dir` is set in `~/.config/nova/nova.toml` and the `brain` skill is installed, run its LINT operation. Otherwise write "no vault" and skip.

### 2. Skills health check
Run the full `health-check` skill, including its shell notes.

### 3. Drift
`health-check` already compared inventories if there is one; reuse that. Add only:
1. **Name mismatch:** folder name differs from the `name:` in `SKILL.md`:
   ```bash
   awk 'FNR==1{fm=0} /^---$/{fm++; next} fm==1 && /^name:/{split(FILENAME,p,"/"); if ($2 != p[length(p)-1]) print "MISMATCH " p[length(p)-1] " name=" $2}' ~/.claude/skills/*/SKILL.md
   ```
2. **Plugins:** compare any plugin list the user keeps with `GET /api/plugins` (fallback `~/.claude/plugins/installed_plugins.json`): installed but unlisted, listed but uninstalled, a different skill set, a different on/off state.

### 3.5 Review queue
Sessions worth a self-improvement review leave a signal file in `~/.local/share/nova/review-queue/*.json`. NOVA's runner turns them into `self-improvement-review` runs, oldest first, at most 1 per hour and 3 per day, so a backlog drains slowly on its own. Do **not** run `self-improvement-review` from here: that would review the same sessions twice.

```bash
ls -1tr ~/.local/share/nova/review-queue/*.json 2>/dev/null | wc -l
curl -s http://127.0.0.1:4700/api/runs | jq -r '[.[] | select(.skill=="self-improvement-review")] | .[0:3][] | "\(.queued_at[0:16]) \(.status)"'
```

Grade it:
- **info** "draining": a review run was queued in the last 48 hours, or the queue is empty;
- **warning** "stuck": signals are waiting and no review run was queued in the last 48 hours (check the runner: `curl -s http://127.0.0.1:4700/api/runner`);
- **warning** "backlog": more than 9 signals (over three days of work at the rate limit).

Never delete signal files and never run the reviews yourself.

### 4. Report
One report with: Memory Health, Notes Health (if a vault is set), Skills Health, Drift, Review Queue, and **Recommended Actions** (numbered, highest priority first).

Ask "Want me to fix any of these?". In a scheduled run (the prompt starts with `Run scheduled routine`) nobody is there to answer: end with the report and the numbered actions, and change nothing.

### 5. Apply fixes (only with approval)
- Fix notes: missing links between related pages, missing index entries, missing frontmatter.
- Skill changes go through NOVA (`POST /api/skills/manage`), never by writing files.
- Update any inventory the user keeps so it matches disk.

## Related
**health-check** (phase 2), **self-improvement-review** (fed by the review queue; NOVA's runner queues it), **spot-patterns** (run after this to find automation ideas).
