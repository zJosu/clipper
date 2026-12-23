#!/usr/bin/env bash
# Production-like local run: builds the frontend once (when sources changed) and starts both servers.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=lib/env.sh
source "$ROOT/scripts/lib/env.sh"   # PORT, WEB_PORT, API_URL, CLIPPER_CORS_ORIGINS
# shellcheck source=lib/motion.sh
source "$ROOT/scripts/lib/motion.sh"  # HyperFrames telemetry off; installs motion/ when missing
ensure_motion

curl -fs http://127.0.0.1:11434/api/version >/dev/null 2>&1 || brew services start ollama >/dev/null 2>&1 || true

cd "$ROOT/frontend"
# Rebuild when sources changed or when the existing build points at another backend URL (it is baked in).
STAMP=.next/.clipper_api_url
if [[ ! -f .next/BUILD_ID ]] || [[ "$(cat "$STAMP" 2>/dev/null)" != "$API_URL" ]] \
   || [[ -n "$(find src public package.json next.config.* -newer .next/BUILD_ID 2>/dev/null | head -1)" ]]; then
  echo "Building frontend for ${API_URL}..."
  NEXT_PUBLIC_API_URL="$API_URL" npm run build
  echo "$API_URL" > "$STAMP"
fi

cleanup() { trap - INT TERM EXIT; kill 0 2>/dev/null || true; }
trap cleanup INT TERM EXIT

(cd "$ROOT/backend" && CLIPPER_LOG_JSON="${CLIPPER_LOG_JSON:-false}" \
  uv run uvicorn app.main:app --host 127.0.0.1 --port "$PORT") &
(cd "$ROOT/frontend" && npx next start -p "$WEB_PORT") &

sleep 2
echo "ClipStudio AI → http://localhost:$WEB_PORT   (API docs: http://127.0.0.1:$PORT/docs)"
command -v open >/dev/null && open "http://localhost:$WEB_PORT" || true
wait
