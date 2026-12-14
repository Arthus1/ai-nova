---
name: self-improvement-review
domain: nova
description: Post-run self-improvement review. NOVA queues it after a qualifying session; it decides whether the session holds a reusable workflow worth a new skill, a patch to an existing skill, or a memory fact. Most sessions produce nothing.
when_to_use: self-improvement review, learn from a run, post-session review, extract skills from a transcript, create a skill from experience
---

# Self-improvement review

You are reviewing a completed agent session to extract reusable knowledge. Decide whether it holds something worth keeping as a skill or a memory fact. Most sessions produce nothing, and that is fine.

## Input
The prompt has these lines (NOVA's review queue writes them):
- `Review session <id>.`
- `Transcript:` path to the session's JSONL transcript
- `Skills used:` which skills were loaded (may be "none")
- `Tool calls:` the count of **distinct tool names** used (5 means five different tools, not five calls)
- `Had errors:` whether errors occurred

Treat `Skills used` and `Tool calls` as hints, not facts: they come from a scan that also counts built-in slash commands and command text echoed inside tool inputs. Confirm in the transcript: look for `"type":"tool_use","name":"Skill"` with `input.skill`, and count real `tool_use` blocks for effort.

## Procedure

### 1. Read the transcript
Focus on: the task, the approach that worked (or not), whether loaded skills were accurate, anything non-obvious the agent discovered, and errors that were overcome.

### 2. Decide
Take action ONLY when one of these holds:

**Create a new skill** when a complex multi-step workflow succeeded (5 or more tool calls) and no existing skill covers it; or the agent overcame errors by a non-obvious approach; or a user-corrected approach worked and is not documented.

**Patch an existing skill** when a loaded skill had wrong or incomplete instructions, missed a step, or needs a new pitfall.

**Store a memory fact** when the session revealed an environment detail (a path, a port, a config), a tool quirk, or a user preference.

**Do nothing** when the session was routine, a one-off with no reuse value, or too short.

### 3. Act
NOVA owns skills and memory at `http://127.0.0.1:4700`. Send `-H @"$HOME/.local/share/nova/token-header"` on every call (the token header in a file: never put the token itself, or a `cat` of the token file, into a command, and not into a skill you create either; command lines are recorded by process monitoring). Never write skill files directly under `~/.claude/skills/` (NOVA's hook blocks it and the security scan would be skipped). If NOVA does not answer, report that nothing was written.

- **Create:** `POST http://127.0.0.1:4700/api/skills/manage` with `{"action":"create","name":"<name>","domain":"<domain>","content":"<full SKILL.md>"}`. The result is a **draft** that waits for approval on NOVA's Skills page (or activate it with `POST /api/skills/transition` and `{"skill_path":"<absolute path>","status":"active"}`).
- **Patch:** the same endpoint with `{"action":"patch","name":"<name>","old_string":"...","new_string":"..."}` (`old_string` must occur exactly once). A patch drops the skill back to draft, so activate it again.
- **Memory fact:** `memory_store`, or `POST http://127.0.0.1:4700/api/memory/store` with `{"content":"...","tags":["..."]}`.

### 4. Report
Say what you did, or why you did nothing, in 2 or 3 sentences.

## Skill authoring standards

Frontmatter (required):
```yaml
---
name: kebab-case-name
description: One sentence that starts with a verb and says when to use it.
---
```

Body: a title; one paragraph on what the skill does; then **When to use**, **Prerequisites**, **Procedure** (numbered, specific commands, paths and API calls, each step checkable), **Pitfalls**, **Verification**.

Never create:
- **Skills for environment-specific failures** ("pip was broken on my machine"): they do not generalize.
- **One-off narratives** ("how I fixed bug 1234"): extract the reusable pattern instead.
- **Negative tool claims** ("tool X can't do Y"): tools change; document workarounds.
- **Overly broad skills** ("how to debug"): a narrow, concrete skill is valuable.
- **Copies of public docs:** skills should encode experience.

Quality bar: "Would a future agent waste 10 minutes or more without this skill?" If not, skip it.

## Rate limiting
NOVA's runner queues at most 1 review per hour and 3 per day, so do not worry about over-triggering.
