#!/usr/bin/env bash
# Lists byte-identical duplicate real facts (memory_conclusions), grouped by content, sorted so duplicate
# rows are consecutive. For each printed group, keep the earliest created_at row and delete the rest via
# memory_batch. Read-only. Safe to run at any time.
set -euo pipefail

DB="${NOVA_MEMORY_DB:-$HOME/.local/share/nova/memory.db}"

if [[ ! -f "$DB" ]]; then
  echo "no_db: $DB not found (set NOVA_MEMORY_DB to override)"
  exit 0
fi

sqlite3 -readonly -separator ' | ' "$DB" "
WITH real AS (
  SELECT * FROM memory_conclusions mc
  WHERE NOT EXISTS (SELECT 1 FROM json_each(mc.tags) WHERE value IN ('consolidated','user_model'))
),
dups AS (
  SELECT content FROM real GROUP BY content HAVING COUNT(*) > 1
)
SELECT real.id, real.created_at, real.content
FROM real JOIN dups ON real.content = dups.content
ORDER BY real.content, real.created_at;
"
