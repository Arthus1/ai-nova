#!/usr/bin/env bash
# Memory health for dream (phase 0.5). Memory lives in NOVA: the API and memory.db in NOVA's data folder.
# Read-only: the database is opened with -readonly and only queried. Override with
# NOVA_URL / NOVA_MEMORY_DB / NOVA_DATA_DIR (where the token header file lives).

set -o pipefail  # a failed curl must reach the || fallbacks below

NOVA_URL="${NOVA_URL:-http://127.0.0.1:4700}"
DATA_DIR="${NOVA_DATA_DIR:-$HOME/.local/share/nova}"
DB="${NOVA_MEMORY_DB:-$DATA_DIR/memory.db}"
# The token goes to curl as a header file, never inside the command: process monitoring records arguments.
HEADER="$DATA_DIR/token-header"
[[ -r "$HEADER" ]] || echo "WARNING: no token header file at $HEADER (NOVA writes it when it starts); NOVA will answer 401" >&2

q() { sqlite3 -readonly "$DB" "$1" 2>/dev/null; }

echo "=== NOVA memory API ==="
curl -sf --max-time 5 -H @"$HEADER" "$NOVA_URL/api/memory/user-model" \
  | jq -r 'if .user_model then "user model: OK" else "user model: EMPTY" end' \
  || echo "user model: UNREACHABLE ($NOVA_URL)"
curl -sf --max-time 5 -H @"$HEADER" "$NOVA_URL/api/memory/search?q=nova&limit=2" \
  | jq -r 'if (.results | length) > 0 then "search: OK" else "search: NO RESULTS" end' \
  || echo "search: UNREACHABLE"

if [[ ! -f "$DB" ]]; then echo "DB not found: $DB"; exit 0; fi

echo ""
echo "=== User model age (hours since the newest user_model fact) ==="
q "SELECT printf('%.1f', (julianday('now') - julianday(MAX(COALESCE(updated_at, created_at)))) * 24)
   FROM memory_conclusions, json_each(tags) je WHERE je.value = 'user_model';"

echo ""
# entries tagged "consolidated" are markers for sessions already processed, not facts
FACTS="SELECT * FROM memory_conclusions WHERE id NOT IN
       (SELECT c.id FROM memory_conclusions c, json_each(c.tags) j WHERE j.value = 'consolidated')"
echo "=== Totals ==="
q "SELECT 'facts: ' || COUNT(*) FROM ($FACTS);"
q "SELECT 'session markers (consolidated): ' || ((SELECT COUNT(*) FROM memory_conclusions) - (SELECT COUNT(*) FROM ($FACTS)));"
q "SELECT 'tags: ' || COUNT(DISTINCT je.value) FROM ($FACTS) f, json_each(f.tags) je;"
q "SELECT 'facts added in the last 7 days: ' || COUNT(*) FROM ($FACTS) WHERE julianday('now') - julianday(created_at) <= 7;"

echo ""
echo "=== Tag distribution, facts only (top 20) ==="
q "SELECT je.value || '|' || COUNT(*) FROM ($FACTS) f, json_each(f.tags) je
   GROUP BY je.value ORDER BY COUNT(*) DESC LIMIT 20;"

echo ""
echo "=== Sessions without facts / total ==="
q "SELECT (SELECT COUNT(*) FROM memory_sessions WHERE id NOT IN
          (SELECT DISTINCT session_id FROM memory_conclusions WHERE session_id IS NOT NULL))
       || '/' || (SELECT COUNT(*) FROM memory_sessions);"
