#!/usr/bin/env bash
# Reports current real-fact usage against NOVA's memory budget (memory.db, memory_conclusions table).
# Read-only. Safe to run at any time.
set -euo pipefail

DB="${NOVA_MEMORY_DB:-$HOME/.local/share/nova/memory.db}"
NOVA_URL="${NOVA_URL:-http://127.0.0.1:4700}"
BUDGET="${NOVA_MEMORY_BUDGET:-}"
if [[ -z "$BUDGET" ]]; then  # NOVA knows its own [memory] budget_chars
  BUDGET=$(curl -sf --max-time 3 "$NOVA_URL/api/overview" 2>/dev/null | jq -r '.memory.budget // empty' 2>/dev/null || true)
fi
BUDGET="${BUDGET:-600000}"

if [[ ! -f "$DB" ]]; then
  echo "status: no_db"
  echo "note: NOVA's memory database not found at $DB (set NOVA_MEMORY_DB to override)"
  exit 0
fi

REAL_WHERE="NOT EXISTS (SELECT 1 FROM json_each(mc.tags) WHERE value IN ('consolidated','user_model'))"

REAL=$(sqlite3 -readonly "$DB" "SELECT COALESCE(SUM(LENGTH(content)),0) FROM memory_conclusions mc WHERE $REAL_WHERE;")
ROWS=$(sqlite3 -readonly "$DB" "SELECT COUNT(*) FROM memory_conclusions mc WHERE $REAL_WHERE;")
DUP_GROUPS=$(sqlite3 -readonly "$DB" "
  SELECT COUNT(*) FROM (
    SELECT content FROM memory_conclusions mc WHERE $REAL_WHERE
    GROUP BY content HAVING COUNT(*) > 1
  );
")
DUP_CHARS=$(sqlite3 -readonly "$DB" "
  SELECT COALESCE(SUM((n-1)*len),0) FROM (
    SELECT LENGTH(content) as len, COUNT(*) as n FROM memory_conclusions mc WHERE $REAL_WHERE
    GROUP BY content HAVING COUNT(*) > 1
  );
")
PCT=$(( REAL * 100 / BUDGET ))

echo "status: ok"
echo "real_chars: $REAL"
echo "budget_chars: $BUDGET"
echo "used_pct: ${PCT}%"
echo "real_rows: $ROWS"
echo "exact_dup_groups: $DUP_GROUPS"
echo "exact_dup_wasted_chars: $DUP_CHARS"
echo "db_path: $DB"
