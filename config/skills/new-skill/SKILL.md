---
name: new-skill
domain: nova
description: 'Build a new skill from a description: "create a new skill", "scaffold a skill", "build a skill for", "make a skill that". Gathers the spec, writes SKILL.md through NOVA so the security scan runs, and verifies it.'
when_to_use: create new skill, scaffold skill, build a skill for, new skill, make a skill that
---

# Scaffold a new skill

Turn an informal spec into a vetted `SKILL.md`.

## Steps

1. **Spec intake.** Get from the user: the skill **name** (kebab-case), **what it does** (outcomes, not implementation), the **trigger phrases** (natural language), the **output format** (report sections, tables, file paths), and the **domain**: a `domain:` value already used by other skills (`GET http://127.0.0.1:4700/api/skills` lists each skill's `domain`), or a new one with the user's consent.
2. **Check for duplicates.** `ls ~/.claude/skills/ ~/.claude/skills-archive/`; do not scaffold a name that exists.
3. **Draft the skill.** If the `skill-creator` skill is available, follow it. Otherwise write it directly:
   - Frontmatter with `name`, `description` (what it does and when to use it, with the trigger phrases) and `domain`.
   - A body with: a one-paragraph purpose, **When to use**, **Prerequisites**, **Procedure** (numbered steps with exact commands, paths and API calls, each checkable), **Pitfalls**, **Verification**.
4. **Install through NOVA, never by writing the folder.** `POST http://127.0.0.1:4700/api/skills/manage` with `{"action":"create","name":"<name>","domain":"<domain>","content":"<full SKILL.md>"}` and `-H @"$HOME/.local/share/nova/token-header"` (or the `skill_create` tool). A skill that calls NOVA from the shell uses that same header file; never put the token itself, or a `cat` of the token file, into a command (command lines are recorded by process monitoring, and the scan warns about it). Scripts go in with `{"action":"write_file","name":"<name>","file_path":"scripts/<file>","file_content":"..."}`. NOVA's security scan runs first and can refuse. The new skill is a draft until it is approved on NOVA's Skills page or activated with `POST /api/skills/transition`.
5. **Verify.** Read the written `SKILL.md`: valid frontmatter with `name` and `description`; the description is specific enough to be found; every path and command it names exists.
6. **Hand back.** Show the path, the triggers, and suggest one dry-run prompt.

## Guardrails
- Keep `SKILL.md` maintainable; move long reference text into `references/` files.
- No personal data, tokens or machine-specific paths in a skill.

## Related
**health-check** validates skills after a build; **spot-patterns** is where a skill idea may come from.
