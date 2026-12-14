#!/bin/bash
# This Mac only. Pulls qwen3.5:9b, writes nova.toml when absent, builds the UI,
# and installs the LaunchAgents. Never removes qwen3:14b or nomic-embed-text.
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
cd "$repo"

host_arch="$(uname -m)"
if [ "$host_arch" = "arm64" ]; then
  # A previously installed x86_64 CPython 3.13 matches ".python-version" and
  # cannot install the arm64 wheels (onnxruntime). Use a native interpreter.
  uv python install cpython-3.13-macos-aarch64
  uv sync --python "$(uv python find cpython-3.13-macos-aarch64)"
else
  if ! uv python find 3.13 >/dev/null 2>&1; then
    uv python install 3.13
  fi
  uv sync
fi

if [ -f ui/package-lock.json ]; then
  npm --prefix ui ci
else
  npm --prefix ui install
fi
npm --prefix ui run build

if ! curl -fsS http://127.0.0.1:11434/api/tags >/dev/null; then
  echo "Ollama is not answering at http://127.0.0.1:11434. Start it with: podman start ollama" >&2
  exit 1
fi

if ! ollama list | awk 'NR>1 {print $1}' | grep -Fxq 'qwen3.5:9b'; then
  ollama pull qwen3.5:9b
fi

mkdir -p "$HOME/.local/share/nova/workspace"
conf_dir="$HOME/.config/nova"
conf="$conf_dir/nova.toml"
if [ -f "$conf" ]; then
  echo "Keeping existing $conf"
else
  mkdir -p "$conf_dir"
  cat > "$conf" <<'EOF'
[server]
host = "127.0.0.1"
port = 4700

[vault]
dir = "/Users/travis/Documents/MBP-M3-RH/Obsidian-Work-Vault/Obsidian-Work"
include = ["AI Brain"]

[ollama]
url = "http://127.0.0.1:11434"

[brain]
boot = "ollama:qwen3.5:9b"

[runs]
workspace = "~/.local/share/nova/workspace"
opencode_bin = "/opt/homebrew/bin/opencode"
opencode_model = "enmaas/rits/zai-org/glm-5-3"

[cursor]
bin = "/Users/travis/.local/bin/agent"

[home]
enabled = false

[kitchen]
enabled = false

[player]
enabled = false

[jev]
lanes = "off"
supervise = "off"
commands = "off"
EOF
  echo "Wrote $conf"
fi

exec "$repo/scripts/install-nova-launchagents.sh"
