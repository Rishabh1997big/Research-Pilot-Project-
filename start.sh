#!/usr/bin/env bash
# Start ResearchPilot: the API plus a UI, in one terminal. Ctrl+C stops everything.
#
#   ./start.sh             API (:8000) + web UI (:3000, Next.js)
#   ./start.sh streamlit   API (:8000) + Streamlit UI (:8501)
#   ./start.sh api         API only
#
# Ports can be changed with API_PORT, WEB_PORT, STREAMLIT_PORT.
set -euo pipefail

cd "$(dirname "$0")"

MODE="${1:-web}"
API_PORT="${API_PORT:-8000}"
WEB_PORT="${WEB_PORT:-3000}"
STREAMLIT_PORT="${STREAMLIT_PORT:-8501}"

case "$MODE" in
  web|streamlit|api) ;;
  *) echo "Usage: $0 [web|streamlit|api]"; exit 1 ;;
esac

command -v uv >/dev/null || { echo "uv is not installed: https://docs.astral.sh/uv/"; exit 1; }
[ -f .env ] || echo "Warning: no .env file. Copy .env.example to .env and add your keys (see README.md)."

echo "==> Installing Python dependencies (uv sync)"
uv sync --quiet

if [ "$MODE" = "web" ]; then
  command -v npm >/dev/null || { echo "npm is not installed (needed for the web UI). Try: $0 streamlit"; exit 1; }
  if [ ! -d web/node_modules ]; then
    echo "==> Installing web UI dependencies (npm install, first run only)"
    (cd web && npm install)
  fi
fi

PIDS=()

stop_all() {
  trap - INT TERM EXIT
  echo
  echo "==> Stopping"
  for pid in "${PIDS[@]}"; do
    # On Windows (Git Bash) kill the whole native process tree; elsewhere a normal kill.
    if [ -r "/proc/$pid/winpid" ] && command -v taskkill >/dev/null; then
      taskkill //F //T //PID "$(cat "/proc/$pid/winpid")" >/dev/null 2>&1 || true
    fi
    kill "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
}
trap stop_all INT TERM EXIT

echo "==> Starting API on http://localhost:$API_PORT (docs: /docs)"
uv run uvicorn app.api.main:app --port "$API_PORT" &
PIDS+=($!)

case "$MODE" in
  web)
    echo "==> Starting web UI on http://localhost:$WEB_PORT"
    (cd web && RESEARCHPILOT_API_URL="${RESEARCHPILOT_API_URL:-http://127.0.0.1:$API_PORT}" \
      npm run dev -- --port "$WEB_PORT") &
    PIDS+=($!)
    ;;
  streamlit)
    echo "==> Starting Streamlit UI on http://localhost:$STREAMLIT_PORT"
    uv run streamlit run ui/streamlit_app.py --server.port "$STREAMLIT_PORT" --server.headless true &
    PIDS+=($!)
    ;;
esac

echo "==> Running. Press Ctrl+C to stop."
wait -n
