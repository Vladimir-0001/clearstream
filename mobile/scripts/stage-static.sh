#!/usr/bin/env bash
# Rebuild the native feature set of iPhone build 10, without taking its server branch.
set -euo pipefail
cd "$(dirname "$0")/.."
hdmi=1298d22dfe1b3a85028481212b3fbf124119bf1a
prefix=clearstream-nas/mobile
root=$(mktemp -d "${TMPDIR:-/tmp}/static-ios.XXXXXXXX")
mkdir "$root/mobile"
git -C ../.. archive "HEAD:$prefix" | tar -xf - -C "$root/mobile"
git -C ../.. archive "$hdmi:$prefix" modules/clear-tv src/{TVRemote.tsx,useTV.ts,tv.ts} test/{tv,tvremote}.test.ts | tar -xf - -C "$root/mobile"
for file in App.tsx src/bridge.ts test/dock.test.ts; do
  git show "$hdmi^:$prefix/$file" > "$root/base"
  git show "$hdmi:$prefix/$file" > "$root/native"
  # The pinned HDMI patch inserts useTV immediately above the old inline glass
  # calculation. Give both historical inputs the same context as the 1.0.6 shell.
  # Leave the actual release source alone and fail on any other merge conflict.
  if [[ "$file" == App.tsx ]] && grep -Fqx '  const glass = glassBar(width, height);' "$root/mobile/$file"; then
    for side in base native; do
      sed -e '/^  \/\/ The web draws the glass bar on a portrait phone only /d' \
          -e 's/^  const glass = GLASS_TOPBAR && width < 768 && height > width;$/  const glass = glassBar(width, height);/' \
        "$root/$side" > "$root/normalized"
      mv "$root/normalized" "$root/$side"
    done
  fi
  # merge-file exits with the number of conflicts. The 1.0.6 shell (#23 pill room, #24 dock width) rewrote the lines
  # the HDMI patch guards with !tv.remote, so App.tsx has exactly four known conflicts; scripts/stage-resolve.ts resolves
  # each to the release's lines plus the patch's guard and stops the stage on any other, changed or missing conflict.
  conflicts=0
  git merge-file -p "$root/mobile/$file" "$root/base" "$root/native" > "$root/merged" || conflicts=$?
  if [[ "$file" == App.tsx ]] && (( conflicts == 4 )); then
    node --disable-warning=MODULE_TYPELESS_PACKAGE_JSON scripts/stage-resolve.ts "$root/merged"
    conflicts=0
  fi
  if (( conflicts )) || grep -q '^<<<<<<< ' "$root/merged"; then
    echo "stage-static: $file has $conflicts unresolved merge conflicts" >&2
    exit 1
  fi
  mv "$root/merged" "$root/mobile/$file"
done
# Tests read web sources from a sibling. Keep them outside the EAS project.
mkdir -p "$root/app/static"
cp ../app/static/{index.html,styles.css,base.css} "$root/app/static/"
git show "$hdmi:clearstream-nas/app/static/app.js" > "$root/app/static/app.js"
mkdir "$root/tests"
cp ../tests/mix_dock.json "$root/tests/"
printf '%s\n' "$root/mobile"
