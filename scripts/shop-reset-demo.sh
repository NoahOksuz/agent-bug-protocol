#!/usr/bin/env bash
# Re-arm the planted bugs between rehearsals: push this project's shop/app.py to GitHub main,
# then restart the live shop from main.
set -euo pipefail
cd "$(dirname "$0")/.."
DEMO=.shopco-demo

[ -d "$DEMO/.git" ] || git clone -q https://github.com/NoahOksuz/shopco-demo.git "$DEMO"
git -C "$DEMO" fetch -q origin
git -C "$DEMO" checkout -q -B main origin/main
cp shop/app.py "$DEMO/shop/app.py"
if ! git -C "$DEMO" diff --quiet -- shop/app.py; then
  git -C "$DEMO" add shop/app.py
  git -C "$DEMO" commit -q -m "Reset demo: re-plant bugs"
  git -C "$DEMO" push -q origin main
  echo "main reset to the bugged shop/app.py"
else
  echo "main already has the bugged shop/app.py"
fi
exec scripts/shop-restart.sh
