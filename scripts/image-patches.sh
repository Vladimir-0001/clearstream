#!/usr/bin/env bash
# image-patches.sh IMAGE: the Debian security updates IMAGE is missing, and its ffmpeg version.
# (docs/SECURITY.md "Image patch cadence"). One summary line:
#   image-patches: IMAGE ffmpeg 7:5.1.9-0+deb12u1 (latest), 0 security updates pending
# Exit 0 when nothing is pending, 1 when security updates are pending, 2 when the check itself could not run.
# It starts a throwaway container from IMAGE as root (apt needs root) with no mounts, no env file and no ports,
# only to run `apt-get update` and read package lists; it never touches a running container.
set -uo pipefail
image=${1:?usage: image-patches.sh IMAGE}
# shellcheck disable=SC2016  # expanded inside the container
inner='
apt-get update -qq >/dev/null 2>&1 || { echo "error apt-get update failed"; exit 0; }
echo "ffmpeg $(dpkg-query -W -f "\${Version}" ffmpeg 2>/dev/null || echo none) $(apt-cache policy ffmpeg | sed -n "s/^ *Candidate: //p")"
apt list --upgradable 2>/dev/null | grep -- "-security" | cut -d/ -f1 | sort -u | sed "s/^/pending /"
'
if ! out=$(timeout 300 docker run --rm --pull never --user 0 --entrypoint /bin/sh --memory 512m \
             --security-opt no-new-privileges "$image" -c "$inner" 2>&1); then
  echo "image-patches: $image check failed: $(tail -1 <<< "$out" | cut -c1-160)"
  exit 2
fi
if grep -q '^error ' <<< "$out" || ! grep -q '^ffmpeg ' <<< "$out"; then
  echo "image-patches: $image check failed: $(grep -m1 '^error ' <<< "$out" | cut -c7-) (no network?)"
  exit 2
fi
read -r _ have candidate < <(grep -m1 '^ffmpeg ' <<< "$out")
[[ $have == "$candidate" ]] && ff="ffmpeg $have (latest)" || ff="ffmpeg $have (Debian has $candidate)"
mapfile -t pending < <(sed -n 's/^pending //p' <<< "$out")
n=${#pending[@]}
list=""
(( n > 0 )) && list=" ($(printf '%s ' "${pending[@]:0:8}" | sed 's/ $//')$( (( n > 8 )) && echo ' ...'))"
echo "image-patches: $image $ff, $n security updates pending$list"
(( n == 0 ))
