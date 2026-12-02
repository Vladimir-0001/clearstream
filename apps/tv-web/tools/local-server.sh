#!/usr/bin/env bash
# Starts a throwaway local Clearstream server from this checkout for TV-app testing.
#   tools/local-server.sh            # media/config/data under ~/.cache/clearstream-apps/tv-web/run
# Admin: "admin" / the password in $RUN/admin-password (generated once, local only).
# Needs the repo's Python deps (a venv with requirements.txt) and ffmpeg. Never point it at production data.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../../.." && pwd)"           # clearstream-nas/
RUN="${RUN:-$HOME/.cache/clearstream-apps/tv-web/run}"
PY="${PY:-$HOME/.cache/clearstream-apps/tv-web/venv/bin/python}"
PORT="${PORT:-$("$HOME/.local/bin/appdir" port clearstream-tvweb-test 2>/dev/null || echo 20008)}"
mkdir -p "$RUN/config" "$RUN/data" "$RUN/media" "$RUN/hls"
if [ ! -s "$RUN/admin-password" ]; then
  head -c 18 /dev/urandom | base64 | tr -d '/+=' > "$RUN/admin-password"; chmod 600 "$RUN/admin-password"
fi
HASH="$(cd "$REPO" && "$PY" -I -c 'import sys; sys.path.insert(0, "."); from app.security import hash_password; print(hash_password(open(sys.argv[1]).read().strip(), n=2**14))' "$RUN/admin-password")"
export CLEARSTREAM_CONFIG_DIR="$RUN/config" CLEARSTREAM_DATA_DIR="$RUN/data" CLEARSTREAM_DOWNLOADS_DIR="$RUN/media" \
  CLEARSTREAM_HLS_DIR="$RUN/hls" CLEARSTREAM_ADMIN_PASSWORD_HASH="$HASH" CLEARSTREAM_QBIT_URL="http://127.0.0.1:9" \
  CLEARSTREAM_MIN_FREE_BYTES=0 CLEARSTREAM_LOG_JSON=false CLEARSTREAM_LOG_LEVEL=WARNING \
  CLEARSTREAM_RATE_LIMIT_LOGIN_PER_MINUTE=1000 CLEARSTREAM_RATE_LIMIT_READ_PER_MINUTE=100000 \
  CLEARSTREAM_RATE_LIMIT_MUTATION_PER_MINUTE=10000
cd "$REPO"
exec nice -n 19 ionice -c3 "$PY" -m uvicorn --factory app.main:app_factory --host 127.0.0.1 --port "$PORT"
