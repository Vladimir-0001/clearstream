#!/usr/bin/env bash
# The demo image for the public host, built from the commit this checkout is on: clearstream-nas:demo-SHA7.
#
# The host belongs to nobody's home, so its image must not carry the notes in our source (names, devices, addresses).
# This makes the tree the public repository gets (oss-export/export.py prepare: the same code, those notes taken out),
# stops if the scan still finds anything, and builds that. Prints the tag; host-setup.sh sends it. Only for the public
# host: the PC's own demo takes an ordinary docker build (docs/APP-STORE-DEMO.md).
#
#   image.sh
#   DOCKER_HOST=ssh://static-demo image.sh     built on the host itself: this PC only makes and checks the tree
set -Eeuo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(git -C "$HERE" rev-parse --show-toplevel)"
sha=$(git -C "$REPO" rev-parse --short=9 HEAD)
work=$(mktemp -d "${TMPDIR:-/tmp}/demo-image.XXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/tree" "$work/state"
git -C "$REPO" archive "$sha:clearstream-nas" | tar -x -C "$work/tree"
export STATE="$work/state" PYTHONDONTWRITEBYTECODE=1
python3 - "$REPO/oss-export" "$work/tree" >&2 <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import export
export.prepare(sys.argv[2])  # not a release: the list made from the household's database isn't needed here
raise SystemExit(1 if export.syntax(sys.argv[2]) or export.scan(sys.argv[2]) else 0)
PY
nice -n 19 ionice -c3 docker build -q --label static.demo.public=1 -t "clearstream-nas:demo-$sha" "$work/tree" >&2
echo "clearstream-nas:demo-$sha"
