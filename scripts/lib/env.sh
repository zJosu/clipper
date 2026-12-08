# Shared by start.sh / dev.sh: resolves ports from the shell environment, then the root .env, then defaults,
# and derives the values that must agree with them (frontend API URL, backend CORS origins).
# shellcheck shell=bash

# NAME → exported from the root .env unless already set in the shell (the shell always wins).
env_from_file() {
  local name="$1" line
  [[ -n "${!name:-}" || ! -f "$ROOT/.env" ]] && return 0
  line="$(grep -E "^[[:space:]]*${name}=" "$ROOT/.env" | tail -1 || true)"
  [[ -z "$line" ]] && return 0
  line="${line#*=}"
  line="${line%\"}"; line="${line#\"}"; line="${line%\'}"; line="${line#\'}"
  export "$name=$line"
}

for _var in CLIPPER_PORT WEB_PORT CLIPPER_CORS_ORIGINS; do env_from_file "$_var"; done
unset _var

PORT="${CLIPPER_PORT:-8000}"
WEB_PORT="${WEB_PORT:-3000}"
# The browser talks to the backend directly: the URL is baked into the frontend at build time.
API_URL="http://127.0.0.1:$PORT"
# The backend must accept the UI's origin, whatever port it runs on.
export CLIPPER_CORS_ORIGINS="${CLIPPER_CORS_ORIGINS:-[\"http://localhost:$WEB_PORT\",\"http://127.0.0.1:$WEB_PORT\"]}"
