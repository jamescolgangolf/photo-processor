#!/bin/bash

CONFIG="$HOME/.config/photoproc/.env"
[ -f "$CONFIG" ] && source "$CONFIG"

if [ -z "$ANTHROPIC_API_KEY" ]; then
  echo "Error: ANTHROPIC_API_KEY not set. Run: ~/scripts/install.sh" >&2
  exit 1
fi

IMAGE="$1"
if [ ! -f "$IMAGE" ]; then
  echo "Error: file not found: $IMAGE" >&2
  exit 1
fi

# Pre-shrink if raw file > 3MB (base64 overhead would push it over Claude's 5MB limit)
API_IMAGE="$IMAGE"
TEMP_API_IMAGE=""
if [ "$(stat -f%z "$IMAGE")" -gt 3145728 ]; then
  TEMP_API_IMAGE=$(mktemp /tmp/seo_resize_XXXXXX.jpg)
  sips -Z 1500 "$IMAGE" --out "$TEMP_API_IMAGE" > /dev/null 2>&1
  API_IMAGE="$TEMP_API_IMAGE"
fi

# Build and send request to Claude API
SEO_NAME=$(python3 -c "
import base64, json, urllib.request, urllib.error, sys, os

original_name = os.path.splitext(os.path.basename('$IMAGE'))[0]

with open('$API_IMAGE', 'rb') as f:
    data = base64.b64encode(f.read()).decode()

payload = json.dumps({
    'model': 'claude-haiku-4-5-20251001',
    'max_tokens': 50,
    'messages': [{
        'role': 'user',
        'content': [
            {
                'type': 'image',
                'source': {'type': 'base64', 'media_type': 'image/jpeg', 'data': data}
            },
            {
                'type': 'text',
                'text': f'The original filename is: {original_name}. Generate a SEO-friendly filename for this sports photo and identify the main subject face position. Reply ONLY in this format: seo-name|X|Y where X is the face horizontal position as a percentage from the left (0-100) and Y is the vertical position from the top (0-100). Filename rules: 4-7 words, lowercase, hyphens, no spaces, no extension. Structure: [player full name]-[tournament or venue name]-[year if visible]. Use the original filename as a strong hint for player names, tournaments, and venues — expand abbreviations and partial names to full names (e.g. "rory" → "rory-mcilroy", "DJ" → "dustin-johnson", "JT" → "justin-thomas"). Follow with the tournament name (e.g. the-masters, us-open, ryder-cup) and venue (e.g. augusta, pebble-beach, bethpage) if identifiable from the filename or image. Never use generic words like "golfer" or "player". If no face is visible use 50|50. Example: rory-mcilroy-the-masters-augusta|48|35'
            }
        ]
    }]
}).encode()

req = urllib.request.Request(
    'https://api.anthropic.com/v1/messages',
    data=payload,
    headers={
        'x-api-key': '$ANTHROPIC_API_KEY',
        'anthropic-version': '2023-06-01',
        'content-type': 'application/json'
    }
)

try:
    with urllib.request.urlopen(req) as resp:
        result = json.loads(resp.read())
        raw = result['content'][0]['text'].strip()
        parts = raw.split('|')
        name = parts[0].strip().lower()
        name = ''.join(c if c.isalnum() or c == '-' else '-' for c in name.replace(' ', '-'))
        name = '-'.join(filter(None, name.split('-')))
        x = parts[1].strip() if len(parts) > 1 else '50'
        y = parts[2].strip() if len(parts) > 2 else '50'
        print(f'{name}|{x}|{y}')
except urllib.error.HTTPError as e:
    print(f'API error: {e.read().decode()}', file=sys.stderr)
    sys.exit(1)
")

[ -n "$TEMP_API_IMAGE" ] && rm -f "$TEMP_API_IMAGE"

if [ -z "$SEO_NAME" ]; then
  echo "Error: could not generate SEO name" >&2
  exit 1
fi

echo "$SEO_NAME"
