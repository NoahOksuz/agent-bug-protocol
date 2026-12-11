#!/usr/bin/env bash
# Re-arm the planted bugs between rehearsals: push this project's shop to your fork's main,
# then restart the live shop from main.
set -euo pipefail
: "${FIX_REPO:?set FIX_REPO to your fork of NoahOksuz/shopco-demo}"
cd "$(dirname "$0")/.."
DEMO=.shopco-demo

[ -d "$DEMO/.git" ] || git clone -q "https://github.com/$FIX_REPO.git" "$DEMO"
git -C "$DEMO" fetch -q origin
git -C "$DEMO" checkout -q -B main origin/main
cp src/abp/shop/app.py "$DEMO/shop/app.py"
if ! git -C "$DEMO" diff --quiet -- shop/app.py; then
  git -C "$DEMO" add shop/app.py
  git -C "$DEMO" commit -q -m "Reset demo: re-plant bugs"
  git -C "$DEMO" push -q origin main
  echo "main reset to the bugged shop"
else
  echo "main already has the bugged shop"
fi
exec scripts/shop-restart.sh
