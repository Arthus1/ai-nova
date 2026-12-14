---
name: health-check
domain: nova
description: 'Audit the skills, plugins, rules and hooks of the agent setup: "audit skills", "check skills health", "audit rules", "are my skills working". Flags YAML problems, duplicate names, broken paths, rule conflicts, plugin security verdicts, and memory-layer problems.'
when_to_use: health check, audit skills, check skills, skill audit, skills health, audit rules, hooks audit, inventory drift, are my skills working, validate skills
---

# Audit skills and rules

A periodic health pass over the agent setup: skills, plugins, rules, hooks and the memory layer. Audit only; change nothing unless the user asks for fixes.

## Scope
- **Skills:** every `SKILL.md` under `~/.claude/skills/` (flat: `<name>/SKILL.md`, grouped by the `domain:` frontmatter). Skip `synced/` (claude.ai copies). Archived skills live in `~/.claude/skills-archive/`.
- **Rules:** `~/.claude/rules/*.md`. **Hooks:** the `hooks` block of `~/.claude/settings.json`.
- **Plugins:** `GET http://127.0.0.1:4700/api/plugins` (answer `{"plugins": [...]}`; each entry has `key`, `version`, `enabled`, `skills`, `hasHooks`, `hasMcp`, `dir`). Fallback: `~/.claude/plugins/installed_plugins.json` and `enabledPlugins` in `settings.json`.
- **Memory layer:** NOVA's memory API, the vault, MCP registration.

NOVA's token goes on every call: `H=@$HOME/.local/share/nova/token-header` and `-H "$H"`. That file holds the token header, so the token never shows up in a command line (which process monitoring records); never put the token itself, or a `cat` of the token file, into a command.

## Skill checks (per file)
1. A leading `---` YAML block exists.
2. `name` is present and equals the folder name.
3. `description` is present and useful (not empty; flag under about 80 characters of real text).
4. Paths named in the body exist (spot-check `~/...` paths with `test -e`).
5. No two active skills share a `name` (read only the frontmatter between the first two `---` lines, not code blocks in the body).

```bash
awk 'FNR==1 && $0!="---"{print "NO FRONTMATTER: " FILENAME}' ~/.claude/skills/*/SKILL.md; grep -L '^name:' ~/.claude/skills/*/SKILL.md
awk 'FNR==1{fm=0} /^---$/{fm++; next} fm==1 && /^name:/{print $2}' ~/.claude/skills/*/SKILL.md | sort | uniq -d
awk 'FNR==1{fm=0} /^---$/{fm++; next} fm==1 && /^name:/{split(FILENAME,p,"/"); if ($2 != p[length(p)-1]) print "MISMATCH " FILENAME " name=" $2}' ~/.claude/skills/*/SKILL.md
```

## Rule checks
1. Each file is plain Markdown with a top-level `#` heading.
2. No references to missing paths or removed skills. Check every `~/...` path in the rules (prints only `MISSING ...` lines):
   ```bash
   grep -ohP '~/[A-Za-z0-9._/-]*[A-Za-z0-9_](?![A-Za-z0-9_ *<{.-])' ~/.claude/rules/*.md | sort -u | sed "s|^~|$HOME|" | LC_ALL=C xargs -r ls -d 2>&1 >/dev/null | sed 's/^ls: cannot access /MISSING /'
   ```
3. **Conflicts:** two always-on rules that contradict each other on the same topic. List the pairs with file paths and mark subjective calls **REVIEW**. Rules that define complementary lanes and cross-reference each other are not conflicts.

## Hooks
If `~/.claude/settings.json` exists, check it parses (`jq . ~/.claude/settings.json`). Every script a hook names must exist; shell hooks must be executable. `uv run nova agents status` (from NOVA's repo) shows what NOVA's own hooks point at.

## Plugin checks
Plugins installed with `claude plugin install` skip NOVA's security scan, so audit them here. Never edit plugin files; report only.
1. **Installed vs enabled:** from `/api/plugins`; check each `dir` exists. A disabled plugin counts as archived.
2. **Plugin skills:** run the per-file skill checks, read-only, on each `<dir>/skills/*/SKILL.md`.
3. **Security** of user and plugin skills: `GET /api/skills` (a bare array) gives each skill's `securityVerdict` and `securityFindings`; `GET /api/skills/detail?id=<id>` adds `trusted` and the findings. Grade by verdict and trust: `dangerous` or `caution` and `trusted` is **info** ("trusted by you"); `dangerous` and not trusted is **error**; `caution` and not trusted is **warning**. Trusting or archiving is the user's call; never do either yourself. Plugins synced from claude.ai cannot be archived from NOVA; they are turned off on claude.ai.
   ```bash
   H=@$HOME/.local/share/nova/token-header; curl -s -H "$H" http://127.0.0.1:4700/api/skills | jq -r '.[] | select(.securityVerdict=="dangerous" or .securityVerdict=="caution") | "\(.securityVerdict) \(.source) \(.id) findings=\(.securityFindings)"'
   ```
4. **Code that runs:** plugins with `hasHooks` or `hasMcp` are **REVIEW**: read their `hooks/hooks.json` or `.mcp.json` and say what they execute.
5. **Name clashes:** a plugin skill whose `name` equals a skill in `~/.claude/skills/` is **info** (usage counts are keyed by the short name, so they merge). Report the count, nothing more.

## Inventory (optional)
If a rules file keeps an inventory of skills and plugins, compare it with disk: skills **listed but missing** and **on disk but not listed**, and plugin keys installed but unlisted or listed but uninstalled. Skip this when no such file exists.

## Memory layer
Failures here are **warnings**; memory is optional but degraded without it.
1. NOVA memory answers: `curl -s --max-time 3 -H @"$HOME/.local/share/nova/token-header" http://127.0.0.1:4700/api/memory/user-model | jq -r 'if .user_model then "OK" else "EMPTY" end'` (no answer is UNREACHABLE) and a search (`http://127.0.0.1:4700/api/memory/search?q=test&limit=2` returns `results`). UNREACHABLE or EMPTY usually means the memory pass is not running.
2. Vault: if `[vault] dir` is set in `~/.config/nova/nova.toml`, the folder exists.
3. MCP: `grep -q '"nova"' ~/.claude.json` (the `nova` server is registered).

## Shell notes
If NOVA's hook is installed, shell commands that mention a skills folder are checked and refused when they might write. Reads that pass: `ls`, `cat`, `head`, `grep`, `awk` without redirects, `sed -n`, `jq`, `curl` without `-o`. Avoid `python3` heredocs, `find -exec` and redirects into skills folders. If a command is refused, do not retry variations: use the Read tool or `jq`, and say which check was refused. Skill changes go through NOVA (`POST /api/skills/manage`, `/api/skills/transition`), never by writing files.

## Report
1. **Summary:** the number of active skills (compare with `GET /api/skills`, which also counts plugin skills).
2. **Issues:** severity (error, warning, info), file, finding.
3. **Recommendations:** the top 3 to 7 fixes.
4. **Plugins:** key, version, enabled, skills, hooks/MCP, security verdict, findings.
5. **Memory layer:** NOVA memory OK / UNREACHABLE / EMPTY; vault OK / MISSING / not set; MCP OK / MISSING.

## Related
**dream** runs this as part of the full maintenance pass; **spot-patterns** can follow it for consolidation ideas.
