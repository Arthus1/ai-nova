---
name: spot-patterns
domain: nova
description: 'Suggest new skills from behavior: "suggest new skills", "what should I automate", "find patterns", "what is repetitive". Mines recent transcripts (and daily notes, if a vault is set) for repeated commands and workflows and ranks candidates by frequency against effort.'
when_to_use: suggest new skills, what should I automate, find patterns, what's repetitive, suggest automation, skill suggestions
---

# Suggest new skills from patterns

Turn recent work into a ranked backlog of **new** skills (skip what already exists).

## Inputs
- **Window:** the last **14 days** by default; the user may say 7 or 30.
- **Existing skills:** names and descriptions from `GET http://127.0.0.1:4700/api/skills` (and `~/.claude/skills-archive/` for archived ones).

## Data sources
1. **Transcripts:** `~/.claude/projects/*/*.jsonl` modified within the window. Look for the same shell commands more than 3 times, similar user prompts across sessions, and multi-step sequences that recur identically.
2. **Daily notes (only if `[vault] dir` is set in `~/.config/nova/nova.toml`):** notes in the window; look for checklists, repeated "run X" lines and manual copy-paste rituals.

## Analysis
- Normalize commands (strip paths, redact secrets) before counting.
- **Filter** patterns already covered by an existing skill's triggers or description.
- **Cluster** near-duplicate patterns into one candidate.

## Output (per candidate)
A table: rank, candidate name, one-line description, trigger phrases, what it automates (bullets), effort (simple, medium or complex), frequency estimate, scaffolded or not. Sort by frequency over effort: frequent and simple first.

## Auto-draft the best candidates
Do not stop at the report: scaffold drafts for up to the top **3** candidates of effort `simple` or `medium`, so the user can approve or reject them on NOVA's **Skills** page. Leave `complex` ones report-only.
- **Skip** a candidate already covered by a skill, or previously rejected (`GET http://127.0.0.1:4700/api/skills/candidates` lists the drafts waiting).
- **Domain:** infer it from the subject; reuse a `domain:` value that exists.
- **Create it through NOVA** so the security scan runs, never by writing the file:
  ```bash
  curl -s -X POST http://127.0.0.1:4700/api/skills/manage \
    -H "Content-Type: application/json" -H "X-Nova-Token: $(cat ~/.local/share/nova/secret)" \
    -d '{"action":"create","name":"<skill-name>","domain":"<domain>","content":"<full SKILL.md>"}'
  ```
  The content has frontmatter (`name`, `description` that says what and when and folds in the trigger phrases) and a body with a purpose line and numbered steps from the "automates" bullets. Do not set `status` yourself: NOVA marks it a draft. If the call fails (name taken, scan blocked), mark that candidate report-only.

## Honesty
If transcripts are sparse, say so and suggest pasting 2 or 3 examples. If nothing qualified for drafting (all complex, all duplicates), say that rather than silently producing zero drafts.

## Related
**NOVA, Skills, drafts:** drafts from this run wait there for approve or reject. **health-check:** avoid proposing duplicates.
