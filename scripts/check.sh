#!/usr/bin/env bash
# Runs linters, type checks, tests and the frontend production build.
# Usage: ./scripts/check.sh [--all]   (--all also runs the integration (real FFmpeg) and slow (Whisper/Ollama) tests)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MARKERS='not slow and not integration'
[[ "${1:-}" == "--all" ]] && MARKERS=''

echo "== Backend: ruff"
(cd "$ROOT/backend" && uv run ruff check app tests scripts)
echo "== Backend: pytest ${MARKERS:+(-m \"$MARKERS\")}"
if [[ -n "$MARKERS" ]]; then
  (cd "$ROOT/backend" && uv run pytest -q -m "$MARKERS")
else
  (cd "$ROOT/backend" && uv run pytest -q)
fi
echo "== Frontend: typecheck, lint, tests"
(cd "$ROOT/frontend" && npm run typecheck && npm run lint && npm test --silent)
echo "== Frontend: production build"
# the stamp is dropped so scripts/start.sh rebuilds for its own backend URL next time
(cd "$ROOT/frontend" && npm run build && rm -f .next/.clipper_api_url)
echo "All checks passed."
