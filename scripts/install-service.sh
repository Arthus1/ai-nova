#!/usr/bin/env bash
# Write systemd user units for NOVA's web core and its runner. It does not enable or start
# them: that stays your call.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
uv_bin="$(command -v uv)"
dir="$HOME/.config/systemd/user"
mkdir -p "$dir"

cat > "$dir/nova.service" <<UNIT
[Unit]
Description=NOVA core (127.0.0.1:4700)
After=network.target

[Service]
ExecStart=$uv_bin run --project $repo nova serve
WorkingDirectory=$repo
Restart=on-failure

[Install]
WantedBy=default.target
UNIT

# SIGTERM lets running agents finish (up to 600 s) before the runner stops
cat > "$dir/nova-runner.service" <<UNIT
[Unit]
Description=NOVA runner (agent runs started in NOVA)
After=network.target

[Service]
ExecStart=$uv_bin run --project $repo nova runner
WorkingDirectory=$repo
KillSignal=SIGTERM
KillMode=mixed
TimeoutStopSec=660
Restart=on-failure

[Install]
WantedBy=default.target
UNIT

echo "Wrote $dir/nova.service and $dir/nova-runner.service"
echo "Build the UI first:  npm --prefix $repo/ui run build"
echo "Then start them:     systemctl --user daemon-reload && systemctl --user enable --now nova nova-runner"
