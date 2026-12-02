#!/usr/bin/env bash
# Unit tests + API client tests in brs-node. Packs manifest, source/Api.brs, source/Http.brs, tests/source and
# components/screens/PlayerScreen.brs (its session flow, tests/source/PlayerTests.brs) into out/tests.zip and runs
# it. With a server, the API tests run against it:
#   CS_SERVER=http://127.0.0.1:PORT CS_USER=admin CS_PASS_FILE=/path/to/password scripts/test.sh
# (Use a local test server with a throwaway account, never a production account.)
set -euo pipefail
cd "$(dirname "$0")/.."
TOOLS="${ROKU_TOOLS:-$HOME/.cache/clearstream-apps/roku/tools}"
NODE="${NODE:-$(command -v node || echo "$HOME/.local/bin/node")}"
"$(dirname "$0")/patch-brs-node.sh" >/dev/null
rm -rf out/tests out/tests.zip
mkdir -p out/tests/source
cp manifest out/tests/
cp source/Api.brs source/Http.brs tests/source/*.brs out/tests/source/
cp components/screens/PlayerScreen.brs out/tests/source/ # day 12 review: its session flow (tests/source/PlayerTests.brs)
(cd out/tests && zip -qr ../tests.zip .)
ARGS=()
if [ -n "${CS_SERVER:-}" ]; then
  ARGS=(-k "server=$CS_SERVER,user=${CS_USER:-admin},pass=$(cat "$CS_PASS_FILE")")
fi
nice -n 19 "$NODE" "$TOOLS/node_modules/brs-node/bin/brs.cli.js" out/tests.zip "${ARGS[@]}" 2>&1 | tee out/tests.log | grep -E "^(PASS|FAIL|SKIP|RESULT|METRIC)"
grep -q "RESULT passed=" out/tests.log && ! grep -q "^FAIL" out/tests.log && ! grep -q "failed= [1-9]" out/tests.log
