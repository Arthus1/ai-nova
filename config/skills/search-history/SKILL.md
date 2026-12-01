---
name: search-history
domain: nova
description: 'Search past agent conversations: "search conversations", "find our past discussion about", "when did we talk about", "search history", "what did we decide about". Greps Claude Code transcripts across projects and returns matches with ids and excerpted exchanges.'
when_to_use: search conversations, find a past discussion, when did we talk about, search history, find in transcripts, what did we decide about
---

# Search conversation history

Find earlier agent conversations by keyword, topic or date in the transcripts on disk.

## Where
Claude Code transcripts: `~/.claude/projects/*/*.jsonl` (one folder per project, one file per session; subagent transcripts are under `subagents/` and are not conversations). Each line is a JSON record; check the format per file. NOVA's own runs are in its database (see `runs-db-inspect`). opencode keeps its sessions in its own storage; search it only if the user asks.

## Steps
1. **Input:** keywords or phrases and an optional date range. If the query is too broad ("the"), ask to narrow it.
2. **Search:** use Grep across `~/.claude/projects/*/*.jsonl` for the keywords. For dates, grep ISO date strings or use file mtimes.
3. **Parse each hit:**
   - **Transcript id:** the filename without `.jsonl` (cite parent sessions, never subagents).
   - **Date:** the record's timestamp field if present, else the file mtime (label it approximate).
   - **Context:** the project folder name, model or title if present.
4. **Present:** group by transcript; show the relevant exchange (a user snippet and the assistant reply snippet), with secrets redacted. If there are too many hits, ask for a second keyword or a date range.

## Limits
- Skip binary or truncated files, with a note.
- Old transcripts may use other JSON shapes; adapt field names.
- If transcripts are not enough, NOVA's memory may hold the decision: `memory_search`.
