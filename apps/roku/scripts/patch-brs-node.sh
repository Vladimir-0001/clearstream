#!/usr/bin/env bash
# Test-harness patch for brs-node (emulator only; the channel is unchanged). brs-node's HTTP comes from a
# browser-style XMLHttpRequest polyfill that refuses a "Cookie" request header and hides "Set-Cookie" responses.
# A real Roku's roUrlTransfer does neither (AddHeader("Cookie", ...) and GetResponseHeadersArray() both work),
# so without this patch the sign-in cannot be exercised in the emulator. Idempotent.
set -euo pipefail
TOOLS="${ROKU_TOOLS:-$HOME/.cache/clearstream-apps/roku/tools}"
F="$TOOLS/node_modules/brs-node/bin/brs.node.js"
sed -i 's/"content-transfer-encoding","cookie","cookie2",/"content-transfer-encoding","x-unsafe-cookie","x-unsafe-cookie2",/' "$F"
sed -i 's/"set-cookie"!==t&&"set-cookie2"!==t&&(e+=/(e+=/' "$F"
grep -q '"x-unsafe-cookie"' "$F" && ! grep -q '"set-cookie"!==t&&"set-cookie2"!==t' "$F" && echo "brs-node patched for Cookie/Set-Cookie"
