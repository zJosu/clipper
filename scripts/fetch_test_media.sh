#!/usr/bin/env bash
# Downloads authorized test videos from the Blender Foundation open movie projects (CC BY 3.0):
#   - Tears of Steel  : live action with dialogue (English)  → dialogue pipeline test
#   - Big Buck Bunny  : animation without dialogue           → visual-only pipeline test
# License: https://creativecommons.org/licenses/by/3.0/  ·  (c) Blender Foundation | mango.blender.org / peach.blender.org
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/test-media"
mkdir -p "$OUT"
fetch() {
  if [[ -s "$2" ]]; then echo "  ✓ $(basename "$2")"; return; fi
  echo "  ↓ $(basename "$2")"
  curl -fL --retry 3 -o "$2.part" "$1" && mv "$2.part" "$2"
}
fetch "https://download.blender.org/demo/movies/ToS/tears_of_steel_720p.mov" "$OUT/tears_of_steel_720p.mov"
if [[ ! -s "$OUT/big_buck_bunny_720p.mov" ]]; then
  fetch "https://download.blender.org/peach/bigbuckbunny_movies/big_buck_bunny_720p_h264.mov.zip" "$OUT/bbb.zip"
  unzip -o -j -q "$OUT/bbb.zip" '*.mov' -d "$OUT" && mv "$OUT"/big_buck_bunny_720p_h264.mov "$OUT/big_buck_bunny_720p.mov" && rm -f "$OUT/bbb.zip"
fi
cat > "$OUT/LICENSES.txt" <<'EOF'
Tears of Steel — (CC) Blender Foundation | mango.blender.org — CC BY 3.0
Big Buck Bunny — (c) copyright 2008, Blender Foundation | www.bigbuckbunny.org — CC BY 3.0
EOF
echo "Test media ready in $OUT"
