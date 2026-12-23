#!/usr/bin/env bash
# ClipStudio AI — one-shot installer for macOS (Apple Silicon).
# Installs system tools with Homebrew, the Python backend (uv, Python 3.12), the Next.js frontend,
# local AI models (Ollama LLM + Whisper) and open-licensed assets. Safe to re-run.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LLM_MODEL="${CLIPPER_LLM_MODEL:-qwen3.5:9b}"
WHISPER_MODEL="${CLIPPER_WHISPER_MODEL:-mlx-community/whisper-large-v3-turbo}"

step() { printf "\n\033[1;35m==>\033[0m \033[1m%s\033[0m\n" "$*"; }
need_brew() { brew list --formula "$1" >/dev/null 2>&1 || brew install "$1"; }

[[ "$(uname -s)" == "Darwin" ]] || { echo "This installer targets macOS."; exit 1; }
command -v brew >/dev/null || { echo "Homebrew is required: https://brew.sh"; exit 1; }

step "System tools (uv, node, ffmpeg-full with libass, deno for yt-dlp, ollama)"
for f in uv node ffmpeg-full deno ollama; do need_brew "$f"; done

step "Ollama service"
brew services start ollama >/dev/null 2>&1 || true
for _ in $(seq 1 20); do curl -fs http://127.0.0.1:11434/api/version >/dev/null && break; sleep 0.5; done

step "Backend (Python 3.12 via uv)"
cd "$ROOT/backend"
uv python install 3.12
uv sync

step "Assets (fonts, face detector)"
"$ROOT/scripts/fetch_assets.sh"

step "AI models"
if ollama list | awk '{print $1}' | grep -qx "$LLM_MODEL"; then echo "  ✓ $LLM_MODEL"; else ollama pull "$LLM_MODEL"; fi
uv run python -c "from huggingface_hub import snapshot_download; snapshot_download('$WHISPER_MODEL'); print('  ✓ $WHISPER_MODEL')"

step "Frontend"
cd "$ROOT/frontend"
npm install --no-fund --no-audit

step "Motion graphics (HyperFrames, telemetry off)"
# shellcheck source=lib/motion.sh
source "$ROOT/scripts/lib/motion.sh"
ensure_motion

[[ -f "$ROOT/.env" ]] || cp "$ROOT/.env.example" "$ROOT/.env"
[[ -f "$ROOT/frontend/.env.local" ]] || echo "NEXT_PUBLIC_API_URL=http://127.0.0.1:8000" > "$ROOT/frontend/.env.local"

step "Done. Start the app with: ./scripts/start.sh  (or ./scripts/dev.sh for development)"
