#!/usr/bin/env bash
# Starts a throwaway local Clearstream server for testing the desktop app.
# Usage: e2e/local-server.sh [state-dir]   (needs a venv with requirements.txt, see README)
# CLEARSTREAM_TEST_MEDIA=dir keeps the synthetic media outside the state dir (made once, reused).
# Makes small synthetic media with ffmpeg, a local admin with a throwaway password, and binds
# 127.0.0.1 on the port appdir allocates to "clearstream-desktop-test".
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
SERVER="$(cd "$HERE/../../.." && pwd)"           # clearstream-nas/
STATE="${1:-${CLEARSTREAM_TEST_STATE:-$HOME/.cache/clearstream-apps/desktop/server}}"
VENV="${CLEARSTREAM_TEST_VENV:-$HOME/.cache/clearstream-apps/desktop/venv}"
PORT="${PORT:-$(~/.local/bin/appdir port clearstream-desktop-test 2>/dev/null | head -1)}"
PASSWORD="${CLEARSTREAM_TEST_PASSWORD:-desktop-test-password-123}"   # throwaway, local only
MEDIA="${CLEARSTREAM_TEST_MEDIA:-$STATE/downloads}"   # media can be shared between fresh states
mkdir -p "$STATE"/{config,data,cache} "$MEDIA"
ff() { nice -n 19 ffmpeg -nostdin -y -loglevel error "$@"; }
# A 4-minute MKV like the greedy-cache validation film: H.264 video (copied by the server) and
# AC-3 audio (converted to AAC), 1280x720 so fragments have a realistic size.
if [ ! -s "$MEDIA/Synthetic Film (2024).mkv" ]; then
  ff -f lavfi -i "testsrc2=size=1280x720:rate=24" -f lavfi -i "sine=frequency=440:sample_rate=48000" \
     -t 240 -c:v libx264 -preset veryfast -b:v 4M -g 48 -pix_fmt yuv420p -c:a ac3 -b:a 192k \
     "$MEDIA/Synthetic Film (2024).mkv"
fi
# Two short episodes of a real show, so the catalog (Cinemeta) knows S1E2 follows S1E1.
for e in 01 02; do
  f="$MEDIA/Larkspur.S01E$e.720p.mkv"
  [ -s "$f" ] || ff -f lavfi -i "testsrc=size=1280x720:rate=24" -f lavfi -i "sine=frequency=$((300 + 10#$e * 100)):sample_rate=48000" \
     -t 150 -c:v libx264 -preset veryfast -b:v 2M -g 48 -pix_fmt yuv420p -c:a aac -b:a 128k "$f"
done
cd "$SERVER"
export CLEARSTREAM_CONFIG_DIR="$STATE/config" CLEARSTREAM_DATA_DIR="$STATE/data" \
  CLEARSTREAM_DOWNLOADS_DIR="$MEDIA" CLEARSTREAM_CACHE_DIR="$STATE/cache" \
  CLEARSTREAM_ADMIN_USERNAME=admin CLEARSTREAM_LOG_JSON=true \
  CLEARSTREAM_QBIT_URL="http://127.0.0.1:9" CLEARSTREAM_RATE_LIMIT_LOGIN_PER_MINUTE=100
CLEARSTREAM_ADMIN_PASSWORD_HASH="$(CLEARSTREAM_NEW_PASSWORD="$PASSWORD" "$VENV/bin/python" -m app.cli hash-password)"
export CLEARSTREAM_ADMIN_PASSWORD_HASH
echo "Clearstream test server: http://127.0.0.1:$PORT  (admin / $PASSWORD)"
exec nice -n 10 "$VENV/bin/python" -m uvicorn --factory app.main:app_factory --host 127.0.0.1 --port "$PORT"
