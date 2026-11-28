#!/usr/bin/env bash
# Restart ShopCo from GitHub main: pull NoahOksuz/shopco-demo, restart the shop, show what's live.
#   scripts/shop-restart.sh            (PORT=8011 scripts/shop-restart.sh to try it on another port)
set -euo pipefail
cd "$(dirname "$0")/.."
PORT="${PORT:-8001}"
LIVE=.shopco-live

[ -d "$LIVE/.git" ] || git clone -q https://github.com/NoahOksuz/shopco-demo.git "$LIVE"
grep -qx shop.log "$LIVE/.git/info/exclude" 2>/dev/null || echo shop.log >> "$LIVE/.git/info/exclude"
git -C "$LIVE" pull -q --ff-only

# stop whatever serves the shop on $PORT
fuser -k "$PORT/tcp" >/dev/null 2>&1 || true
pkill -f "uvicorn.*--port $PORT( |$)" >/dev/null 2>&1 || true
sleep 1

# start the shop from the GitHub clone, with this project's venv
nohup uv run uvicorn shop.app:app --app-dir "$LIVE" --host 127.0.0.1 --port "$PORT" \
  > "$LIVE/shop.log" 2>&1 < /dev/null &
disown

for _ in $(seq 1 40); do
  [ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/")" = 200 ] && break
  sleep 0.5
done
[ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/")" = 200 ] \
  || { echo "ShopCo did not come up on :$PORT, see $LIVE/shop.log"; exit 1; }

echo "ShopCo restarted at $(git -C "$LIVE" log -1 --format='%h: %s')"
