#!/usr/bin/env bash
# NOVA backup to a mounted drive or folder: the Claude Code setup (skills, rules, settings), the notes vault
# when [vault] dir is set, NOVA's databases (consistent copies) and data files, and NOVA's config and secrets.
# Usage: nova-backup-run.sh <mount-point>. Never deletes, never unmounts (the backup skill does that).
# Overrides: NOVA_DATA_DIR, NOVA_CONFIG (nova.toml). NOVA_BACKUP_SKIP_MOUNTPOINT=1 skips the `mountpoint -q`
# check (for tests only: a temp folder is not a mount).
set -euo pipefail

MOUNT="${1:-}"
if [[ "$MOUNT" != /* || ! -d "$MOUNT" ]]; then
  echo "ERROR: mount point '${MOUNT}' must be an existing absolute path (usage: $0 <mount-point>)" >&2
  exit 1
fi
if [[ "$MOUNT" == *"'"* || "$MOUNT" == *$'\n'* ]]; then
  echo "ERROR: mount point must not contain a single quote or a newline" >&2
  exit 1
fi
if [[ "${NOVA_BACKUP_SKIP_MOUNTPOINT:-}" != 1 ]] && ! mountpoint -q "$MOUNT"; then
  echo "ERROR: $MOUNT is not a mount point" >&2
  exit 1
fi
DEST="$MOUNT/nova-backup"
HOME_DIR="${HOME}"
ND="${NOVA_DATA_DIR:-$HOME_DIR/.local/share/nova}"
CONF="${NOVA_CONFIG:-$HOME_DIR/.config/nova/nova.toml}"
STATS_FILE="$(mktemp "${TMPDIR:-/tmp}/nova-backup-stats.XXXXXX")"
trap 'rm -f "$STATS_FILE"' EXIT
FAILED=0
TS_FILE="$(date '+%Y%m%d-%H%M%S')"

umask 077
mkdir -p -m 700 "$DEST/nova-data" "$DEST/nova-secrets" "$DEST/claude"
chmod 700 "$DEST" "$DEST/claude" "$DEST/nova-data" "$DEST/nova-secrets"
echo "Backup destination: $DEST"

count_dest() {
  local label="$1" path="$2"
  if [[ -d "$path" ]]; then
    local n size
    n=$(find "$path" -type f 2>/dev/null | wc -l)
    size=$(du -sh "$path" 2>/dev/null | awk '{print $1}')
    echo "$label|$n|$size" >> "$STATS_FILE"
  elif [[ -f "$path" ]]; then
    local size
    size=$(du -sh "$path" 2>/dev/null | awk '{print $1}')
    echo "$label|1|$size" >> "$STATS_FILE"
  else
    echo "$label|0|missing" >> "$STATS_FILE"
  fi
}

row_failed() {
  echo "ERROR: $1 failed: $2" >&2
  echo "$1|0|failed" >> "$STATS_FILE"
  FAILED=1
}

# rsync exit 24 (files vanished while copying) is fine; anything else fails the row, the script goes on.
rsync_row() {
  local label="$1" rc=0; shift
  rsync -a "$@" || rc=$?
  if [[ "$rc" -ne 0 && "$rc" -ne 24 ]]; then
    row_failed "$label" "rsync exit $rc"
    return 1
  fi
}

# sync_dir <label> <src dir> <dest dir> [rsync args...]
sync_dir() {
  local label="$1" src="$2" dst="$3"; shift 3
  echo "==> $label"
  if [[ -d "$src" ]]; then
    mkdir -p "$dst"
    rsync_row "$label" "$@" "$src/" "$dst/" || return 0
  fi
  count_dest "$label" "$dst"
}

# sync_file <label> <src file> <dest file> [rsync args...]
sync_file() {
  local label="$1" src="$2" dst="$3"; shift 3
  echo "==> $label"
  if [[ -f "$src" ]]; then
    mkdir -p "$(dirname "$dst")"
    rsync_row "$label" "$@" "$src" "$dst" || return 0
  fi
  count_dest "$label" "$dst"
}

# the notes vault: [vault] dir in nova.toml (nothing when it is not set)
vault_dir() {
  python3 -c 'import os, sys, tomllib
try:
    with open(sys.argv[1], "rb") as f:
        found = tomllib.load(f).get("vault", {}).get("dir")
except (OSError, ValueError):
    sys.exit(0)
if isinstance(found, str) and found:
    print(os.path.expanduser(found))' "$CONF"
}

C="${HOME_DIR}/.claude"
CLAUDE_EXCL=(--exclude='__pycache__' --exclude='.git' --exclude='node_modules' --chmod=D700,F600)
for item in skills skills-archive skills-quarantine rules; do
  sync_dir "claude/${item}/" "${C}/${item}" "$DEST/claude/${item}" "${CLAUDE_EXCL[@]}"
done
sync_file "claude/settings.json" "${C}/settings.json" "$DEST/claude/settings.json" --chmod=D700,F600

VAULT="$(vault_dir || true)"
if [[ -n "$VAULT" ]]; then
  sync_dir "vault/" "$VAULT" "$DEST/vault" --exclude='.git' --exclude='node_modules' --exclude='.obsidian/workspace.json'
else
  echo "==> vault: [vault] dir is not set, skipped"
fi

echo "==> nova databases"
for name in nova memory auth; do
  [[ -f "$ND/$name.db" ]] || continue
  mkdir -p "$DEST/nova-data/db"
  if ! command -v sqlite3 >/dev/null 2>&1; then
    row_failed "nova-data/db/$name" "sqlite3 not installed"
  else
    part="$DEST/nova-data/db/.$name-${TS_FILE}.db.partial"
    if sqlite3 -cmd ".timeout 5000" "$ND/$name.db" ".backup '$part'"; then
      chmod 600 "$part"
      mv -f "$part" "$DEST/nova-data/db/$name-${TS_FILE}.db"
    else
      rm -f "$part"
      row_failed "nova-data/db/$name" "sqlite3 .backup"
    fi
  fi
done
count_dest "nova-data/db/" "$DEST/nova-data/db"

sync_dir "nova-data/files/" "$ND" "$DEST/nova-data/files" \
  --exclude='*.db' --exclude='*.db-wal' --exclude='*.db-shm' --exclude='/voice/whisper/' \
  --exclude='/voice/voices/' --exclude='/kitchen/img/' --exclude='/kitchen/profile/' --exclude='runner.lock' --exclude='/backups/'

sync_dir "nova-secrets/config/" "$(dirname "$CONF")" "$DEST/nova-secrets/config" --chmod=D700,F600

TS="$(date '+%Y-%m-%d %H:%M:%S')"
[[ "$FAILED" -eq 0 ]] && { echo "Last backup: $TS" > "$DEST/.last-backup"; chmod 600 "$DEST/.last-backup"; }
echo "Timestamp: $TS"

echo "==> totals"
du -sh "$DEST"
echo "---STATS---"
cat "$STATS_FILE"
echo "---ENDSTATS---"

sync
if [[ "$FAILED" -ne 0 ]]; then
  echo "BACKUP_INCOMPLETE: at least one row failed (see ERROR lines)" >&2
  exit 1
fi
echo BACKUP_DONE
