#!/bin/sh
# Builds dist/com.clearstream.tv_<version>_all.ipk from launcher/ with LG's ares-package
# (npm @webos-tools/cli). ARES defaults to the copy under ~/.cache/clearstream-apps/tv-web/tools.
set -eu
HERE="$(cd "$(dirname "$0")/.." && pwd)"
ARES="${ARES:-$HOME/.cache/clearstream-apps/tv-web/tools/node_modules/.bin}"
NODE_DIR="$(dirname "$(command -v node || echo "$HOME/.local/bin/node")")"
OUT="$HERE/dist"
STAGE="$OUT/webos"
rm -rf "$STAGE" && mkdir -p "$STAGE"
for f in index.html launcher.css launcher.js wordmark.svg appinfo.json icon.png largeIcon.png splash.png; do
  cp "$HERE/launcher/$f" "$STAGE/"
done
PATH="$NODE_DIR:$PATH" nice -n 19 "$ARES/ares-package" --no-minify "$STAGE" -o "$OUT"
ls -l "$OUT"/*.ipk
