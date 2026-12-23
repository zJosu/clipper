#!/usr/bin/env bash
# Development mode: backend with auto-reload + Next.js dev server. Ctrl+C stops both.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=lib/env.sh
source "$ROOT/scripts/lib/env.sh"   # PORT, WEB_PORT, API_URL, CLIPPER_CORS_ORIGINS
# shellcheck source=lib/motion.sh
source "$ROOT/scripts/lib/motion.sh"  # HyperFrames telemetry off; installs motion/ when missing
ensure_motion

curl -fs http://127.0.0.1:11434/api/version >/dev/null 2>&1 || brew services start ollama >/dev/null 2>&1 || true

cleanup() { trap - INT TERM EXIT; kill 0 2>/dev/null || true; }
trap cleanup INT TERM EXIT

(cd "$ROOT/backend" && CLIPPER_LOG_JSON="${CLIPPER_LOG_JSON:-false}" \
  uv run uvicorn app.main:app --host 127.0.0.1 --port "$PORT" --reload --reload-dir app) &
(cd "$ROOT/frontend" && NEXT_PUBLIC_API_URL="$API_URL" npx next dev -p "$WEB_PORT") &

echo "Backend  → http://127.0.0.1:$PORT/docs"
echo "Frontend → http://localhost:$WEB_PORT"
wait
