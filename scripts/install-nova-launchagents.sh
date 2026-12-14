#!/bin/bash
# Install macOS LaunchAgents for Nova's page and runner. Does not write nova.toml.
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
launch_dir="${NOVA_LAUNCH_AGENTS_DIR:-$HOME/Library/LaunchAgents}"
log_dir="${NOVA_LOG_DIR:-$HOME/Library/Logs}"
wrapper="$repo/scripts/nova-launchd-wrapper.sh"

usage() {
  echo "Usage: $0 [--uninstall]"
}

uninstall=0
while [ $# -gt 0 ]; do
  case "$1" in
    --uninstall) uninstall=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
done

if [ "$(uname -s)" != "Darwin" ]; then
  echo "LaunchAgents are macOS-only." >&2
  exit 2
fi

uid="$(id -u)"
domain="gui/${uid}"

bootout_label() {
  local label="$1"
  local plist="$launch_dir/${label}.plist"
  if [ -f "$plist" ]; then
    launchctl bootout "$domain" "$plist" 2>/dev/null || launchctl unload "$plist" 2>/dev/null || true
  fi
}

if [ "$uninstall" -eq 1 ]; then
  for label in com.nova.serve com.nova.runner; do
    bootout_label "$label"
    rm -f "$launch_dir/${label}.plist"
    echo "Removed $label"
  done
  exit 0
fi

mkdir -p "$launch_dir" "$log_dir"
chmod +x "$wrapper"

write_plist() {
  local label="$1" role="$2" logfile="$3"
  cat > "$launch_dir/${label}.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${label}</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>-lc</string>
    <string>exec ${wrapper} ${role}</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>10</integer>
  <key>StandardOutPath</key>
  <string>${logfile}</string>
  <key>StandardErrorPath</key>
  <string>${logfile}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HOME</key>
    <string>${HOME}</string>
  </dict>
</dict>
</plist>
EOF
}

write_plist com.nova.serve serve "$log_dir/nova-serve.log"
write_plist com.nova.runner runner "$log_dir/nova-runner.log"

load_plist() {
  local label="$1"
  local plist="$launch_dir/${label}.plist"
  bootout_label "$label"
  launchctl bootstrap "$domain" "$plist"
  echo "Loaded $label"
}

load_plist com.nova.serve
load_plist com.nova.runner
echo "Nova LaunchAgents installed."
echo "  Restart: launchctl kickstart -k gui/${uid}/com.nova.serve"
echo "  Restart: launchctl kickstart -k gui/${uid}/com.nova.runner"
