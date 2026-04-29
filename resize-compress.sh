#!/bin/bash
set -e

TARGET_W=1856
TARGET_H=1044
MAX_KB=100

if [ $# -lt 2 ]; then
  echo "Usage: $(basename "$0") <image.jpg> \"seo name here\""
  echo "Example: $(basename "$0") GettyImages-123.jpg \"rory mcilroy wins the masters\""
  exit 1
fi

INPUT="$1"
SEO_NAME=$(echo "$2" | tr '[:upper:]' '[:lower:]' | tr ' ' '-' | tr -cd 'a-z0-9-')

if [ ! -f "$INPUT" ]; then
  echo "Error: file not found: $INPUT"
  exit 1
fi

DIR=$(dirname "$INPUT")
OUTPUT_DIR="$DIR/processed"
mkdir -p "$OUTPUT_DIR"
OUTPUT="$OUTPUT_DIR/${SEO_NAME}.jpg"

# Get original dimensions
ORIG_W=$(sips -g pixelWidth "$INPUT" | awk '/pixelWidth/ {print $2}')
ORIG_H=$(sips -g pixelHeight "$INPUT" | awk '/pixelHeight/ {print $2}')
echo "Original:  ${ORIG_W}x${ORIG_H} — $(basename "$INPUT")"

# Scale to cover target dimensions (maintain aspect ratio)
read -r NEW_W NEW_H <<< "$(awk -v ow="$ORIG_W" -v oh="$ORIG_H" -v tw="$TARGET_W" -v th="$TARGET_H" 'BEGIN {
  scale_w = tw / ow; scale_h = th / oh
  scale = (scale_w > scale_h) ? scale_w : scale_h
  nw = int(ow * scale + 0.5); nh = int(oh * scale + 0.5)
  if (nw < tw) nw = tw
  if (nh < th) nh = th
  print nw, nh
}')"

FACE_X="${3:-50}"
FACE_Y="${4:-50}"

TEMP1=$(mktemp /tmp/resize_XXXXXX.jpg)
TEMP2=$(mktemp /tmp/crop_XXXXXX.jpg)
trap 'rm -f "$TEMP1" "$TEMP2"' EXIT

sips -z "$NEW_H" "$NEW_W" "$INPUT" --out "$TEMP1" > /dev/null

# Face-aware crop: shift only as much as needed to keep the face inside the frame.
# sips --cropOffset is relative to the default center crop position.
# Default crop window: rows [crop_start, crop_start+TARGET_H], cols [crop_start_w, crop_start_w+TARGET_W]
CROP_OFF_H=$(awk -v nh="$NEW_H" -v th="$TARGET_H" -v fy="$FACE_Y" 'BEGIN {
  face_px = nh * fy / 100
  crop_start = int((nh - th) / 2)
  crop_end   = crop_start + th
  if (face_px < crop_start)      offset = int(face_px - crop_start)
  else if (face_px > crop_end)   offset = int(face_px - crop_end)
  else                           offset = 0
  max_off = int((nh - th) / 2)
  if (offset < -max_off) offset = -max_off
  if (offset > max_off)  offset = max_off
  print offset
}')
CROP_OFF_W=$(awk -v nw="$NEW_W" -v tw="$TARGET_W" -v fx="$FACE_X" 'BEGIN {
  face_px = nw * fx / 100
  crop_start = int((nw - tw) / 2)
  crop_end   = crop_start + tw
  if (face_px < crop_start)      offset = int(face_px - crop_start)
  else if (face_px > crop_end)   offset = int(face_px - crop_end)
  else                           offset = 0
  max_off = int((nw - tw) / 2)
  if (offset < -max_off) offset = -max_off
  if (offset > max_off)  offset = max_off
  print offset
}')

sips -c "$TARGET_H" "$TARGET_W" --cropOffset "$CROP_OFF_H" "$CROP_OFF_W" "$TEMP1" --out "$TEMP2" > /dev/null

echo "Resized:   ${TARGET_W}x${TARGET_H}"

# Iterate quality until under MAX_KB
MAX_BYTES=$(( MAX_KB * 1024 ))
SAVED=0
for Q in 80 60 40 30 20 15 10 8 5; do
  sips --setProperty formatOptions "$Q" "$TEMP2" --out "$OUTPUT" > /dev/null
  SIZE=$(stat -f%z "$OUTPUT")
  echo "Quality $Q: $((SIZE / 1024))KB"
  if [ "$SIZE" -le "$MAX_BYTES" ]; then
    SAVED=1
    break
  fi
done

if [ "$SAVED" -eq 0 ]; then
  echo "Warning: could not compress under ${MAX_KB}KB — final size: $((SIZE / 1024))KB"
fi

echo "Saved:     $OUTPUT"
