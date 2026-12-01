---
name: skill-lifecycle
domain: nova
description: Weekly review of all skills (including plugin skills) that moves unused ones from active to inactive to archived using NOVA's usage telemetry, and merges overlapping stale skills.
when_to_use: skill lifecycle check, lifecycle review, prune unused skills, archive stale skills, skill consolidation
---

# skill-lifecycle

A weekly pass over the skills. It uses NOVA's usage telemetry (`view_count`, `use_count`, `patch_count`, `provenance`, `pinned`, `absorbed_into`) and each skill's frontmatter `execution_stats.last_used`.

## Thresholds
- `active_to_inactive_days`: **60**
- `inactive_to_archived_days`: **60** more (120 days from last use)

Use these unless the user gives others.

## Steps
1. **Telemetry:** `GET http://127.0.0.1:4700/api/skills/usage` with `-H "X-Nova-Token: $(cat ~/.local/share/nova/secret)"`. The answer is `{"usage": [...]}` with `skill_name`, the counts, `provenance`, `pinned`, `absorbed_into`.
2. **Skills:** `GET /api/skills` lists every skill. User skills are `source: "user"`; archived ones live in `~/.claude/skills-archive/`. **Plugin skills** are `source: "plugin"` (`id` is `<plugin>:<skill>`): their files belong to `claude plugin`, so never patch or backfill them. Use the telemetry `last_used_at` date as their last use; with none, skip them this run. A plugin skill with `status: archived` means its plugin is disabled.
3. **Parse `execution_stats` with a real YAML parser** (key order varies; never match fixed line positions): take the block between the first two `---` lines and read `last_used`, `use_count`, `status`, for example
   ```bash
   sed -n '2,/^---$/p' "$SKILL_PATH" | python3 -c 'import sys, yaml; d = yaml.safe_load(sys.stdin.read().rsplit("---", 1)[0]) or {}; es = d.get("execution_stats") or {}; print(es.get("last_used"), es.get("use_count"), es.get("status"))'
   ```
4. **Missing `last_used` or `execution_stats`:** backfill, do not skip. Patch the skill through NOVA (`POST /api/skills/manage` with `action: "patch"`, or the `skill_patch` tool; never write the file) to add `execution_stats` with `last_used: <today>`, `use_count: 0`, `status: active`. The date is a floor, not a real last use; treat the skill as active this run.
   Every manage write also puts a top-level `status: draft` in the frontmatter. Clear it as the **last** write for that skill in this pass with `POST /api/skills/candidates/<name>/approve` (body `{"skill_path": "<absolute path>"}`, token header); a later patch brings the draft marker back.
5. **Skip** a skill with `pinned: 1`, or with `absorbed_into` set (already merged).
6. **Transitions** (only skills with an explicit `last_used`):
   - **active to inactive:** days since use at least 60 and (`use_count` below 3 or missing). Skills with `use_count` 3 or more get 30 extra days.
   - **inactive to archived:** days since use at least 120. Archive with `POST /api/skills/transition` (`{"skill_path": "<absolute path>", "status": "archived"}`), which moves the folder to `~/.claude/skills-archive/<name>/`.
   - **Plugin skills** have no inactive state (enabled or archived). Treat the inactive rule as a candidate list and the archive rule as the trigger. Archiving disables **every** skill, hook and MCP server of that plugin, so only do it when all of the plugin's skills meet the archive rule and none is pinned or recently used; otherwise list the plugin in the report. Undo with `status: active`. Never uninstall a plugin.
7. **Consolidation** (after the transitions; skip plugin skills): group inactive skills by `domain`. If 2 or more in one domain have overlapping descriptions (over 50% shared words) and a combined `use_count` below 5, create one umbrella skill with `skill_create`, mark each absorbed skill with `POST /api/skills/usage/<name>/absorb` (body `{"absorbed_into": "<umbrella>"}`, token header) and archive it. Never delete without the user's say.
8. **Never transition** the infrastructure skills, whatever the numbers: `dream`, `health-check`, `backup`, `skill-lifecycle`, `self-improvement-review`, `memory-observe`, `memory-consolidate`, `memory-sync`.
9. **Report** the counts: skills moved to inactive, moved to archived, consolidated, backfilled; or "all skills healthy".
