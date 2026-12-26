#!/usr/bin/env bash
# Local Linux gate. Keep the test budget independent of time in the desktop queue.
set -euo pipefail
cd "$(dirname "$0")/.."
if (( $# > 1 )) || [[ $# == 1 && $1 != --generated ]]; then
  echo "Usage: $0 [--generated]" >&2
  exit 2
fi
for tool in static-dev node ffmpeg git timeout; do
  command -v "$tool" >/dev/null || { echo "Missing prerequisite: $tool" >&2; exit 2; }
done
export LC_ALL=en_US.UTF-8 TZ=UTC VIEWING_REQUIRED=1 TMPDIR=/dev/shm
unset CS_STATIC_DIR
exec static-dev slot viewing-journey --browser --max-load 6 -- bash -s -- "$(date +%s%3N)" "${1:-}" <<'RUN'
set -eu
echo "queue_ms=$(($(date +%s%3N)-$1))"
if ! awk '/^full/ {split($2,a,"="); exit (a[2]>10)}' /proc/pressure/io ||
   ! awk '{exit ($1>=6)}' /proc/loadavg; then
  echo "Host pressure guard. No test started." >&2
  exit 75
fi
if ! node -e 'const p=require("./tests/sheet_browser.js").chrome(); if(!p) process.exit(1); require("node:fs").accessSync(p, 1)' ||
   ! encoders=$(timeout -s KILL 5s ffmpeg -hide_banner -encoders 2>/dev/null) ||
   ! grep -q 'libvpx ' <<<"$encoders"; then
  echo "Missing Chrome/Chromium or FFmpeg with libvpx" >&2
  exit 2
fi
if ! revision=$(git rev-parse HEAD) || ! assets=$(git rev-parse HEAD:./app/static); then
  echo "Missing checkout or web assets" >&2
  exit 2
fi
if [[ -n $(git status --porcelain -- app/static) ]]; then
  echo "Uncommitted web assets. Cannot identify the tested revision." >&2
  exit 2
fi
echo "revision=$revision assets=$assets node=$(node -v)"
if [[ $2 == --generated ]]; then
  python=${VIEWING_PYTHON:-"$HOME/.cache/clearstream-apps/trickplay/venv/bin/python"}
  if ! command -v "$python" >/dev/null || ! command -v tar >/dev/null ||
     ! "$python" -IB -c 'import starlette'; then
    echo "Missing tar or Python with Starlette (set VIEWING_PYTHON)" >&2
    exit 2
  fi
  start=$(date +%s%3N)
  scratch=$(mktemp -d "$TMPDIR/viewing-assets.XXXXXXXX")
  trap 'rm -rf -- "$scratch"' EXIT
  # Build from the recorded commit, outside the working tree. Only the
  # disposable copy is served. Keep unversioned files available as usual.
  set -o pipefail
  git archive "$revision" -- app/__init__.py app/assets.py app/strip.py app/static | tar -x -C "$scratch"
  "$python" -IB - "$scratch" <<'PY'
import hashlib
import shutil
import sys
from pathlib import Path

root = Path(sys.argv[1])
sys.path.insert(0, str(root))
from app.assets import Assets, Shell

static = root / "app/static"
assets = Assets(static)
shell = Shell(assets.version_urls((static / "index.html").read_text()))
out = root / "served"
shutil.copytree(static, out)
for name, body in assets.bodies.items():
    (out / name).write_bytes(body)
(out / "index.html").write_bytes(shell.body)
for name in ("app.js", "index.html"):
    print(name, hashlib.sha256((out / name).read_bytes()).hexdigest())
PY
  export CS_STATIC_DIR="$scratch/served"
  echo "generation_ms=$(($(date +%s%3N)-start))"
fi
start=$(date +%s%3N)
rc=0
node --test --test-concurrency=1 tests/viewing_journey_browser.cjs tests/viewing_resume_browser.cjs || rc=$?
echo "execution_ms=$(($(date +%s%3N)-start)) test_rc=$rc"
exit "$rc"
RUN
