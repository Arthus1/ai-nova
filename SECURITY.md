# Security

NOVA runs on your own machine and can control agents, your smart home and your files, so security problems matter.

## Reporting a vulnerability

Please do **not** open a public issue. Report it privately instead:
**[Report a vulnerability](https://github.com/Arthus1/ai-nova/security/advisories/new)** (the repository's
Security tab). Only the maintainer sees the report.

Include what you found, how to reproduce it, and what an attacker could do with it. You can expect a first answer
within a week. Once a fix is released, you are credited in the advisory unless you would rather not be.

## Supported versions

Only the latest release and `main` get security fixes.

## Scope

In scope: the NOVA core and runner, its web UI, the LAN listener (`[remote]`), the MCP server, the skill security
scan, and anything that could let a page, a note, a skill or an agent's output make NOVA act without your yes.

Out of scope: problems in the tools NOVA drives (Claude Code, opencode, Ollama, Home Assistant, ...) unless NOVA
makes them worse; please report those to their projects.
