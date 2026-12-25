#!/usr/bin/env bash
# Downloads open-licensed runtime assets: subtitle fonts (SIL OFL) and the YuNet face detector (MIT/Apache).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
FONTS="$ROOT/backend/assets/fonts"
MODELS="$ROOT/backend/assets/models"
mkdir -p "$FONTS" "$MODELS"

fetch() { # url dest
  if [[ -s "$2" ]]; then echo "  ✓ $(basename "$2")"; return; fi
  echo "  ↓ $(basename "$2")"
  curl -fsSL --retry 3 -o "$2.part" "$1" && mv "$2.part" "$2"
}

echo "Fonts (Google Fonts, SIL Open Font License):"
GF="https://github.com/google/fonts/raw/main/ofl"
fetch "$GF/montserrat/Montserrat%5Bwght%5D.ttf"  "$FONTS/Montserrat[wght].ttf"
fetch "$GF/inter/Inter%5Bopsz,wght%5D.ttf"        "$FONTS/Inter[opsz,wght].ttf"
fetch "$GF/bebasneue/BebasNeue-Regular.ttf"       "$FONTS/BebasNeue-Regular.ttf"
fetch "$GF/anton/Anton-Regular.ttf"               "$FONTS/Anton-Regular.ttf"
fetch "$GF/poppins/Poppins-ExtraBold.ttf"         "$FONTS/Poppins-ExtraBold.ttf"
fetch "$GF/poppins/Poppins-SemiBold.ttf"          "$FONTS/Poppins-SemiBold.ttf"

# libass cannot select weights inside variable fonts (it falls back to a system font), so subtitles burned by
# FFmpeg need STATIC files. libass matches them by their legacy family name ("Montserrat ExtraBold", ...).
echo "Static weights for libass (SIL Open Font License):"
MS="https://github.com/JulietaUla/Montserrat/raw/master/fonts/ttf"
for w in Regular Medium SemiBold Bold ExtraBold Black; do
  fetch "$MS/Montserrat-$w.ttf" "$FONTS/Montserrat-$w.ttf"
done
for w in Regular Medium Bold Black; do
  fetch "$GF/poppins/Poppins-$w.ttf" "$FONTS/Poppins-$w.ttf"
done
INTER_WEIGHTS=(Regular Medium SemiBold Bold ExtraBold Black)
need_inter=0
for w in "${INTER_WEIGHTS[@]}"; do [[ -s "$FONTS/Inter-$w.ttf" ]] || need_inter=1; done
if [[ $need_inter == 1 ]]; then
  echo "  ↓ Inter static TTFs (rsms/inter v4.1 release)"
  TMPD="$(mktemp -d)"
  trap 'rm -rf "$TMPD"' EXIT
  curl -fsSL --retry 3 -o "$TMPD/inter.zip" "https://github.com/rsms/inter/releases/download/v4.1/Inter-4.1.zip"
  for w in "${INTER_WEIGHTS[@]}"; do
    unzip -o -j -q "$TMPD/inter.zip" "extras/ttf/Inter-$w.ttf" -d "$FONTS"
  done
else
  for w in "${INTER_WEIGHTS[@]}"; do echo "  ✓ Inter-$w.ttf"; done
fi

echo "Face detector (OpenCV Zoo YuNet):"
fetch "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx" \
      "$MODELS/face_detection_yunet_2023mar.onnx"

echo "Active speaker detection (Smart Crop of conversations):"
fetch "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx" \
      "$MODELS/face_recognition_sface_2021dec.onnx"          # SFace, Apache 2.0
SK="https://github.com/k2-fsa/sherpa-onnx/releases/download"
fetch "$SK/speaker-recongition-models/wespeaker_en_voxceleb_resnet34.onnx" \
      "$MODELS/speaker-embedding-wespeaker-resnet34.onnx"    # WeSpeaker, Apache 2.0
if [[ -s "$MODELS/speaker-segmentation-pyannote-3.0.onnx" ]]; then
  echo "  ✓ speaker-segmentation-pyannote-3.0.onnx"
else
  echo "  ↓ speaker-segmentation-pyannote-3.0.onnx"           # pyannote segmentation 3.0, MIT
  SEGD="$(mktemp -d)"
  curl -fsSL --retry 3 -o "$SEGD/seg.tar.bz2" "$SK/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
  tar xjf "$SEGD/seg.tar.bz2" -C "$SEGD"
  mv "$SEGD/sherpa-onnx-pyannote-segmentation-3-0/model.onnx" "$MODELS/speaker-segmentation-pyannote-3.0.onnx"
  rm -rf "$SEGD"
fi
echo "Assets ready."
