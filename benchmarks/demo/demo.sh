#!/usr/bin/env bash
# dsh-blood demo video: LIVE measurements -> HyperFrames composition -> mp4.
# Re-record:  bash benchmarks/demo/demo.sh
# No number in the video is hardcoded: measure.py measures everything into
# measurements.json, build_composition.py bakes those values into
# composition/index.html, and HyperFrames renders it.
#
# Pipeline: measure (measure.py, best-of-5 + grounded counters, extracted
# verbatim from the old PIL demo.sh) -> build (build_composition.py) ->
# render (npx hyperframes render).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
BLOOD_BIN="$REPO_ROOT/out/dsh-blood"
OFFICIAL_BIN="${DSH_BIN:-dsh}"
OUT_MP4="$SCRIPT_DIR/demo.mp4"
COMP_DIR="$SCRIPT_DIR/composition"

for tool in python3 ffmpeg ffprobe npx; do
  command -v "$tool" >/dev/null || { echo "missing tool: $tool" >&2; exit 1; }
done
[ -x "$BLOOD_BIN" ] || { echo "missing binary: $BLOOD_BIN" >&2; exit 1; }
[ -f "$COMP_DIR/hyperframes.json" ] || { echo "missing composition scaffold: $COMP_DIR/hyperframes.json" >&2; exit 1; }

echo "== [1/3] measuring live (best-of-5 rounds + grounded counters) =="
REPO_ROOT="$REPO_ROOT" BLOOD_BIN="$BLOOD_BIN" OFFICIAL_BIN="$OFFICIAL_BIN" \
  python3 "$SCRIPT_DIR/measure.py"

echo "== [2/3] building HyperFrames composition from measurements.json =="
python3 "$SCRIPT_DIR/build_composition.py"

echo "== [3/3] rendering with HyperFrames =="
(cd "$COMP_DIR" && npx hyperframes render --quality looks -o "$OUT_MP4")

echo "== done: $OUT_MP4"
ffprobe -v error -show_entries format=duration,size -show_entries stream=width,height,r_frame_rate,codec_name -of default=noprint_wrappers=1 "$OUT_MP4"
