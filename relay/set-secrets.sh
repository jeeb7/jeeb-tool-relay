#!/bin/sh
# Sets the relay's two secrets. Run it yourself: it asks for the Discord webhook link,
# and makes a fresh app key that it puts both in Cloudflare and in the app's defaults.json.
set -e
cd "$(dirname "$0")"
DEFAULTS=../client/chatrelay/defaults.json
RELAY_URL="${1:-}"

KEY=$(openssl rand -hex 24)
printf '%s' "$KEY" | npx wrangler secret put APP_KEY

echo
echo "Now paste the Discord webhook URL (it won't be shown) and press Enter:"
npx wrangler secret put WEBHOOK_URL

python3 - "$DEFAULTS" "$KEY" "$RELAY_URL" <<'EOF'
import json, sys
path, key, url = sys.argv[1:4]
try:
    data = json.load(open(path))
except Exception:
    data = {}
data["app_key"] = key
if url:
    data["relay_url"] = url
json.dump(data, open(path, "w"), indent=2)
print(f"\nSaved the app key{' and relay address' if url else ''} into {path}")
EOF
echo "Done."
