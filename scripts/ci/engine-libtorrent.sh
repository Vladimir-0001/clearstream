#!/usr/bin/env bash
# The opening engine's libtorrent for CI's real-engine tests (day 27; docs/CI.md "Day 27: the real engine in CI").
#
#   scripts/ci/engine-libtorrent.sh PYTHON DIR     # prints DIR once libtorrent imports from it
#
# Installs opening_engine/requirements.txt (libtorrent 2.0.11, one self-contained wheel per CPU, pinned by SHA-256)
# into DIR with PYTHON's pip: --require-hashes, binary only, no dependencies, no .pyc, no cache. The engine image
# installs the very same pin (opening_engine/Dockerfile). run.sh puts DIR on PYTHONPATH for pytest and sets
# CLEARSTREAM_LIBTORRENT=required, so a broken install fails the run instead of skipping the engine's tests.
set -Eeuo pipefail
cd "$(dirname "$0")/../.."
py=${1:?usage: engine-libtorrent.sh PYTHON DIR} dir=${2:?usage: engine-libtorrent.sh PYTHON DIR}
if ! PYTHONPATH="$dir" "$py" -c 'import libtorrent' 2>/dev/null; then
  rm -rf "$dir"
  "$py" -m pip install -q --disable-pip-version-check --no-cache-dir --no-compile --no-deps --only-binary=:all: \
    --require-hashes --target "$dir" -r opening_engine/requirements.txt >&2
fi
PYTHONPATH="$dir" "$py" -c 'import libtorrent; print("engine-libtorrent:", libtorrent.__version__)' >&2
echo "$dir"
