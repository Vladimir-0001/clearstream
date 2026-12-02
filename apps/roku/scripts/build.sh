#!/usr/bin/env bash
# Compile and lint with BrighterScript + bslint, then zip a sideloadable channel: out/clearstream-roku.zip.
# Tools live outside the repo: ROKU_TOOLS (default ~/.cache/clearstream-apps/roku/tools), installed with
#   npm install --prefix "$ROKU_TOOLS" brighterscript @rokucommunity/bslint roku-deploy brs-node
set -euo pipefail
cd "$(dirname "$0")/.."
TOOLS="${ROKU_TOOLS:-$HOME/.cache/clearstream-apps/roku/tools}"
NODE="${NODE:-$(command -v node || echo "$HOME/.local/bin/node")}"
export NODE_PATH="$TOOLS/node_modules"
rm -rf out
nice -n 19 "$NODE" "$TOOLS/node_modules/brighterscript/dist/cli.js" --project bsconfig.json
# bsc exits non-zero on errors; also fail on warnings so the channel stays clean.
if nice -n 19 "$NODE" "$TOOLS/node_modules/brighterscript/dist/cli.js" --project bsconfig.json 2>&1 | grep -qE " (warning|error) "; then
  echo "bsc/bslint reported diagnostics" >&2
  exit 1
fi
(cd out/staging && zip -qr -X ../clearstream-roku.zip .)
echo "Built $(pwd)/out/clearstream-roku.zip ($(du -h out/clearstream-roku.zip | cut -f1))"
