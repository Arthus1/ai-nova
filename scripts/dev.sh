#!/usr/bin/env bash
# Run the core with auto-reload and the Vite dev server (hot reload, proxies /api to the core).
# Open http://127.0.0.1:5173 while developing; http://127.0.0.1:4700 serves the last build.
set -euo pipefail
cd "$(dirname "$0")/.."
trap 'kill 0' EXIT
uv run uvicorn --factory nova.api:app_from_config --host 127.0.0.1 --port 4700 --reload --reload-dir src &
npm --prefix ui run dev
