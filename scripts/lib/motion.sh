# Shared by install.sh / start.sh / dev.sh: installs the motion graphics renderer (HyperFrames + GSAP, the
# motion/ Node package) when it is missing, with HyperFrames telemetry and update checks turned off.
# Motion graphics are optional: a failure here only prints a warning (Capabilities shows what is missing).
# shellcheck shell=bash

export HYPERFRAMES_NO_TELEMETRY=1 DO_NOT_TRACK=1 HYPERFRAMES_NO_UPDATE_CHECK=1 \
  HYPERFRAMES_NO_AUTO_INSTALL=1 HYPERFRAMES_NO_OPTIONAL_INSTALL=1

ensure_motion() {
  local dir="$ROOT/motion"
  [[ -f "$dir/package.json" ]] || return 0
  if ! command -v node >/dev/null 2>&1; then
    echo "  ! Node.js not found: motion graphics disabled (brew install node)"
    return 0
  fi
  if [[ ! -f "$dir/node_modules/hyperframes/bin/hyperframes.mjs" || ! -f "$dir/node_modules/gsap/dist/gsap.min.js" \
        || "$dir/package-lock.json" -nt "$dir/node_modules/.package-lock.json" ]]; then
    echo "Installing the motion graphics renderer (HyperFrames)..."
    (cd "$dir" && npm ci --no-fund --no-audit --loglevel=error) \
      || { echo "  ! npm ci failed in motion/: motion graphics disabled"; return 0; }
  fi
  # headless Chrome used by HyperFrames (downloaded once to ~/.cache/hyperframes)
  if [[ ! -d "$HOME/.cache/hyperframes/chrome" ]]; then
    echo "Downloading the headless browser for motion graphics (once, ~200 MB)..."
    (cd "$dir" && node node_modules/hyperframes/bin/hyperframes.mjs browser ensure >/dev/null) \
      || echo "  ! could not download the headless browser: motion graphics disabled"
  fi
}
