#!/bin/bash

CONFIG="$HOME/.config/photoproc/.env"
[ -f "$CONFIG" ] && source "$CONFIG"

WATCH_DIR="$HOME/Downloads"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
LOG="$HOME/.config/photoproc/watcher.log"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $1" | tee -a "$LOG"; }

log "Watcher started — monitoring $WATCH_DIR"

/opt/homebrew/bin/fswatch -0 --event Created --event Renamed "$WATCH_DIR" \
| while IFS= read -r -d '' file; do

  # Only process JPGs directly in Downloads (not in processed/)
  [[ "$file" =~ \.(jpg|JPG|jpeg|JPEG)$ ]] || continue
  [[ "$file" == *"/processed/"* ]] && continue

  log "Detected: $file"

  # Wait for file to finish writing (size stabilises)
  prev_size=-1
  for i in $(seq 1 30); do
    curr_size=$(stat -f%z "$file" 2>/dev/null || echo 0)
    [ "$curr_size" -eq "$prev_size" ] && [ "$curr_size" -gt 0 ] && break
    prev_size=$curr_size
    sleep 1
  done

  log "Generating SEO name..."
  RESULT=$("$SCRIPT_DIR/seo-name.sh" "$file" 2>>"$LOG")
  if [ $? -ne 0 ] || [ -z "$RESULT" ]; then
    log "ERROR: could not generate SEO name for $file"
    continue
  fi

  SEO_NAME=$(echo "$RESULT" | cut -d'|' -f1)
  FACE_X=$(echo "$RESULT" | cut -d'|' -f2)
  FACE_Y=$(echo "$RESULT" | cut -d'|' -f3)

  log "SEO name: $SEO_NAME (face: ${FACE_X}% ${FACE_Y}%)"
  "$SCRIPT_DIR/resize-compress.sh" "$file" "$SEO_NAME" "$FACE_X" "$FACE_Y" 2>>"$LOG"
  log "Done: ~/Downloads/processed/${SEO_NAME}.jpg"

done
