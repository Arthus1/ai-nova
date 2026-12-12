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

They are constants at the top of `scripts/lifecycle.py`.

## Steps
1. **Plan:** run the skill's planner. It only reads (NOVA's API and the SKILL.md files), and it applies every threshold and skip rule below:
   ```bash
   python3 ~/.claude/skills/skill-lifecycle/scripts/lifecycle.py
   ```
   Act on its JSON: `to_inactive`, `to_archived`, `backfill`, `plugins_to_archive`, `merge_candidates`. Report `errors` (frontmatter that cannot be read). `skipped` says why a skill was left out.
2. **Do not read the SKILL.md files with inline Python or a heredoc.** The skill write gate refuses commands that name the skills folder and could write, and it cannot tell that such code only reads. If the planner fails, report its error and stop; do not rebuild it in a temporary script.
3. **Every write goes through NOVA** (`http://127.0.0.1:4700`, with `-H "X-Nova-Token: $(cat ~/.local/share/nova/secret)"`). Never edit a SKILL.md directly, also not where a link leads: a skill `skipped` as `link` belongs to another tool, so leave it alone.
4. **`backfill`** (no usable `last_used`): patch the skill (`POST /api/skills/manage` with `action: "patch"`, or the `skill_patch` tool) so that `execution_stats` has `last_used: <today>`, `use_count: 0`, `status: active`; keep the values the plan shows it already has. The date is a floor, not a real last use.
   Every manage write also puts a top-level `status: draft` in the frontmatter. Clear it as the **last** write for that skill in this pass with `POST /api/skills/candidates/<name>/approve` (body `{"skill_path": "<path from the plan>"}`, token header); a later patch brings the draft marker back.
5. **Transitions:** `POST /api/skills/transition` (body `{"skill_path": "<path from the plan>", "status": "inactive"}` or `"archived"`, token header). The rules behind the plan:
   - **active to inactive:** days since use at least 60; skills with `use_count` 3 or more get 30 extra days.
   - **inactive to archived:** days since use at least 120. Archiving moves the folder to `~/.claude/skills-archive/<name>/`.
   - **Plugin skills** have no inactive state (enabled or archived), and their files are never patched. Archiving disables **every** skill, hook and MCP server of that plugin, so `plugins_to_archive` holds only plugins whose skills all have a recorded last use at least 120 days ago. Plugins synced from claude.ai are never listed: they can only be turned off there. Undo with `status: active`. Never uninstall a plugin.
   - **Never moved:** skills with `pinned: 1` or `absorbed_into` set, links, and the infrastructure skills `brain`, `dream`, `health-check`, `backup`, `skill-lifecycle`, `self-improvement-review`, `memory-observe`, `memory-consolidate`, `memory-sync`.
6. **Consolidation** (after the transitions): `merge_candidates` are pairs of inactive skills in one domain with overlapping descriptions and a combined `use_count` below 5. Read both. If they do the same job, create one umbrella skill with `skill_create`, mark each absorbed skill with `POST /api/skills/usage/<name>/absorb` (body `{"absorbed_into": "<umbrella>"}`, token header) and archive it. Never delete without the user's say.
7. **Report** the counts: skills moved to inactive, moved to archived, consolidated, backfilled; or "all skills healthy".
