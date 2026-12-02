#!/bin/sh
# Builds the Samsung Tizen widget from launcher/.
# - With Tizen Studio's CLI (`tizen` on PATH or TIZEN=/path/to/tizen) and a certificate profile
#   (PROFILE, default "clearstream"; see README): a signed dist/Clearstream.wgt ready for `tizen install`.
# - Without it: dist/Clearstream-unsigned.wgt, the same files zipped. A TV refuses an unsigned widget;
#   sign it on a machine with Tizen Studio (README, "Samsung TV").
set -eu
HERE="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$HERE/dist"
STAGE="$OUT/tizen"
rm -rf "$STAGE" && mkdir -p "$STAGE"
for f in index.html launcher.css launcher.js wordmark.svg config.xml icon-tizen.png; do
  cp "$HERE/launcher/$f" "$STAGE/"
done
TIZEN="${TIZEN:-$(command -v tizen || true)}"
if [ -n "$TIZEN" ]; then
  nice -n 19 "$TIZEN" package -t wgt -s "${PROFILE:-clearstream}" -- "$STAGE"
  mv "$STAGE"/*.wgt "$OUT/Clearstream.wgt"
  ls -l "$OUT/Clearstream.wgt"
else
  rm -f "$OUT/Clearstream-unsigned.wgt"
  (cd "$STAGE" && python3 -I -c 'import sys, zipfile, os
with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED) as z:
    for f in sorted(os.listdir(".")):
        z.write(f)' "$OUT/Clearstream-unsigned.wgt")
  echo "Tizen CLI not found: wrote an UNSIGNED widget (sign it before installing; see README)."
  ls -l "$OUT/Clearstream-unsigned.wgt"
fi
