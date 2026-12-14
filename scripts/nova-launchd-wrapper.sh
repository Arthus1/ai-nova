#!/bin/bash
# launchd entrypoint for Nova. Argument: serve | runner
# Bash 3.2 (macOS /bin/bash): no mapfile, no associative arrays.
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
cd "$repo"

export PATH="${PATH:+$PATH:}${HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

role="${1:-}"
case "$role" in
  serve|runner) ;;
  *) echo "nova-launchd: use serve or runner" >&2; exit 2 ;;
esac

if [ "$role" = "serve" ]; then
  command -v uv >/dev/null 2>&1 || { echo "nova-launchd: missing uv" >&2; exit 1; }
  exec uv run --project "$repo" nova serve
fi

env_file="${NOVA_ENV_FILE:-$HOME/.cursor/agentic-os.env}"
key_file="${NOVA_ENMAAS_KEY_FILE:-/Users/travis/enmaas_key}"

load_selected_env() {
  local file="$1" line name value
  [ -f "$file" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    line=${line%$'\r'}
    case "$line" in
      ''|\#*) continue ;;
    esac
    case "$line" in
      export\ *) line=${line#export } ;;
    esac
    case "$line" in
      *=*) ;;
      *) continue ;;
    esac
    name=${line%%=*}
    value=${line#*=}
    case "$name" in
      ENMAAS_API_KEY|CURSOR_API_KEY) ;;
      *) continue ;;
    esac
    if [ "${value#\"}" != "$value" ] && [ "${value%\"}" != "$value" ]; then
      value=${value#\"}
      value=${value%\"}
    fi
    if [ "$name" = "ENMAAS_API_KEY" ]; then
      ENMAAS_API_KEY=$value
      export ENMAAS_API_KEY
    else
      CURSOR_API_KEY=$value
      export CURSOR_API_KEY
    fi
  done < "$file"
}

load_selected_env "$env_file"

if [ -z "${ENMAAS_API_KEY:-}" ] && [ -f "$key_file" ]; then
  mode=$(stat -f '%Lp' "$key_file" 2>/dev/null || stat -c '%a' "$key_file" 2>/dev/null || true)
  case "$mode" in
    600) ;;
    *) echo "nova-launchd: $key_file is not mode 600" >&2; exit 1 ;;
  esac
  ENMAAS_API_KEY=$(cat "$key_file")
  ENMAAS_API_KEY=${ENMAAS_API_KEY%$'\n'}
  export ENMAAS_API_KEY
fi

if [ -z "${ENMAAS_API_KEY:-}" ]; then
  echo "nova-launchd: ENMAAS_API_KEY is missing from $env_file" >&2
  exit 1
fi

for tool in uv opencode agent; do
  command -v "$tool" >/dev/null 2>&1 || { echo "nova-launchd: missing $tool" >&2; exit 1; }
done

if [ -z "${CURSOR_API_KEY:-}" ]; then
  status_text=$(agent status 2>&1 || true)
  case "$status_text" in
    *"Not logged in"*)
      echo "nova-launchd: Cursor runs need agent login or CURSOR_API_KEY" >&2
      ;;
  esac
fi

exec uv run --project "$repo" nova runner
