#!/bin/bash
# Nova health check for this Mac. Read-only unless --heal.
# Bash 3.2: no mapfile, no associative arrays.
set -u

QUICK=0
HEAL=0
HEAL_RERUN="${HEAL_RERUN:-0}"
HEAL_DID=0

for arg in "$@"; do
  case "$arg" in
    --quick) QUICK=1 ;;
    --heal) HEAL=1 ;;
    -h|--help)
      cat <<'EOF'
Nova health check — page, runner, Ollama models, and the EnMaas key file.

Usage:
  ./scripts/health-check-nova.sh            # read-only
  ./scripts/health-check-nova.sh --quick    # skip the model list and Cursor login
  ./scripts/health-check-nova.sh --heal     # start Ollama and the LaunchAgents, then re-check once

The key value is never printed. A missing dashboard is a warning: Nova does not require it.
EOF
      exit 0
      ;;
    *) echo "Unknown option: $arg (try --quick, --heal, or --help)" >&2; exit 2 ;;
  esac
done

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'
FAIL=0
WARN=0
PASS=0
pass() { printf "  ${GREEN}OK${NC}   %s\n" "$1"; PASS=$((PASS + 1)); }
warn() { printf "  ${YELLOW}WARN${NC} %s\n" "$1"; WARN=$((WARN + 1)); }
fail() { printf "  ${RED}FAIL${NC} %s\n" "$1"; FAIL=$((FAIL + 1)); }
section() { printf "\n${CYAN}== %s ==${NC}\n" "$1"; }

export PATH="${HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:${PATH:-}"
repo="$(cd "$(dirname "$0")/.." && pwd)"
conf="$HOME/.config/nova/nova.toml"
env_file="$HOME/.cursor/agentic-os.env"
key_file="${NOVA_ENMAAS_KEY_FILE:-$HOME/enmaas_key}"
uid="$(id -u)"

agent_print() { launchctl print "gui/${uid}/$1" 2>/dev/null; }
agent_loaded() { agent_print "$1" >/dev/null 2>&1; }
agent_running() { agent_print "$1" | grep -q 'state = running'; }

section "Config"
if [ -f "$conf" ]; then
  pass "nova.toml exists"
  if grep -q 'boot = "ollama:qwen3.5:9b"' "$conf"; then
    pass "notes brain is ollama:qwen3.5:9b"
  else
    fail "nova.toml boot model is not ollama:qwen3.5:9b"
  fi
  if grep -q 'lanes = "off"' "$conf" && grep -q 'supervise = "off"' "$conf" && grep -q 'commands = "off"' "$conf"; then
    pass "Jev switches are off"
  else
    warn "a Jev switch is not off"
  fi
  if grep -q 'sk-oai-' "$conf" || grep -q 'ENMAAS_API_KEY' "$conf"; then
    fail "nova.toml contains an EnMaas secret"
  else
    pass "nova.toml has no EnMaas secret"
  fi
else
  fail "missing $conf — run scripts/configure-nova-travis.sh"
fi

if [ -d "$HOME/.local/share/nova/workspace" ]; then
  pass "default workspace exists"
else
  fail "missing ~/.local/share/nova/workspace"
fi

section "Key"
# Presence only. Never print the value.
if [ -f "$env_file" ] && grep -Eq '^[[:space:]]*(export[[:space:]]+)?ENMAAS_API_KEY=.+' "$env_file"; then
  pass "ENMAAS_API_KEY is named in ~/.cursor/agentic-os.env"
elif [ -f "$key_file" ]; then
  mode=$(stat -f '%Lp' "$key_file" 2>/dev/null || stat -c '%a' "$key_file" 2>/dev/null || true)
  if [ "$mode" = "600" ]; then
    pass "key file is mode 600 ($key_file)"
  else
    fail "key file is not mode 600 ($key_file)"
  fi
else
  fail "no ENMAAS_API_KEY in the env file and no key file"
fi

section "Ollama"
if curl -fsS --max-time 3 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
  pass "Ollama answers on :11434"
  if [ "$QUICK" -eq 0 ]; then
    names=$(curl -fsS --max-time 5 http://127.0.0.1:11434/api/tags | python3 -c 'import json,sys; print("\n".join(m.get("name","") for m in json.load(sys.stdin).get("models",[])))')
    for model in qwen3.5:9b qwen3:14b nomic-embed-text:latest; do
      if printf '%s\n' "$names" | grep -Fxq "$model"; then
        pass "model $model"
      else
        if [ "$model" = "qwen3.5:9b" ]; then
          fail "model $model is missing"
        else
          warn "model $model is missing (Open Brain uses it)"
        fi
      fi
    done
  fi
else
  fail "Ollama is not answering. Start AI Brain: ~/start-ai-brain.sh"
  if [ "$HEAL" -eq 1 ] && command -v podman >/dev/null 2>&1; then
    podman start ollama >/dev/null 2>&1 && HEAL_DID=1
  fi
fi

section "LaunchAgents"
for label in com.nova.serve com.nova.runner; do
  if agent_running "$label"; then
    pass "$label is running"
  elif agent_loaded "$label"; then
    fail "$label is loaded but not running"
    if [ "$HEAL" -eq 1 ]; then
      launchctl kickstart -k "gui/${uid}/$label" >/dev/null 2>&1 && HEAL_DID=1
    fi
  else
    fail "$label is not loaded"
  fi
done
if [ "$HEAL" -eq 1 ] && { ! agent_loaded com.nova.serve || ! agent_loaded com.nova.runner; }; then
  if [ -f "$conf" ] && [ -x "$repo/scripts/install-nova-launchagents.sh" ]; then
    "$repo/scripts/install-nova-launchagents.sh" && HEAL_DID=1
  fi
fi

section "Nova"
if curl -fsS --max-time 5 http://127.0.0.1:4700/api/health >/dev/null 2>&1; then
  pass "http://127.0.0.1:4700/api/health"
else
  fail "Nova page is not answering on :4700"
fi

if [ "$QUICK" -eq 0 ]; then
  runner=$(curl -fsS --max-time 5 http://127.0.0.1:4700/api/runner 2>/dev/null || true)
  if [ -n "$runner" ]; then
    alive=$(printf '%s' "$runner" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("alive"))')
    count=$(printf '%s' "$runner" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(len((d.get("models") or {}).get("opencode") or []))')
    cursor=$(printf '%s' "$runner" | python3 -c 'import json,sys; d=json.load(sys.stdin); print("auto" in ((d.get("models") or {}).get("cursor") or []))')
    if [ "$alive" = "True" ]; then pass "runner is alive"; else fail "runner heartbeat is not alive"; fi
    if [ "$count" -gt 0 ] 2>/dev/null; then pass "OpenCode lists $count models"; else warn "OpenCode model list is empty"; fi
    if [ "$cursor" = "True" ]; then pass "Cursor is offered (auto)"; else fail "Cursor is not offered"; fi
  else
    fail "GET /api/runner failed"
  fi
  if command -v opencode >/dev/null 2>&1; then pass "opencode on PATH"; else fail "opencode is not on PATH"; fi
  if command -v agent >/dev/null 2>&1; then pass "agent on PATH"; else fail "agent is not on PATH"; fi
  if [ -f "$repo/ui/dist/index.html" ]; then pass "UI build exists"; else fail "UI build missing — run scripts/configure-nova-travis.sh"; fi
fi

section "Neighbors"
dash_secret="$HOME/.local/share/agentic-os-dashboard/secret"
dash_code="000"
if [ -f "$dash_secret" ]; then
  dash_code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 -H "X-Dashboard-Token: $(cat "$dash_secret")" http://127.0.0.1:3888/ || true)
fi
if [ "$dash_code" = "200" ]; then
  pass "Agentic OS Dashboard answers on :3888"
else
  warn "Agentic OS Dashboard did not answer 200 on :3888 (Nova still runs without it)"
fi

echo ""
echo "=============================="
printf "Results: ${GREEN}%s passed${NC}, ${YELLOW}%s warnings${NC}, ${RED}%s failed${NC}\n" "$PASS" "$WARN" "$FAIL"

if [ "$HEAL" -eq 1 ] && [ "$HEAL_DID" -eq 1 ] && [ "$HEAL_RERUN" -eq 0 ]; then
  echo "Heal applied — re-running health check..."
  echo ""
  rerun=""
  [ "$QUICK" -eq 1 ] && rerun="--quick"
  exec env HEAL_RERUN=1 "$0" $rerun
fi

if [ "$FAIL" -eq 0 ]; then
  printf "${GREEN}Nova healthy${NC} (review warnings if any)\n"
  exit 0
fi
printf "${RED}Fix the failures above, then re-run: ./scripts/health-check-nova.sh${NC}\n"
echo "  Or: ./scripts/health-check-nova.sh --heal"
exit 1
