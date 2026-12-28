#!/bin/sh
# Prints the .env lines for deployment/gpu/docker-compose.intel.yml: the Intel (vendor 0x8086) render node's minor
# number (the cgroup rule's) and its group, after a comment naming the node. Never by node number: on a host with
# two cards renderD128 may be the other one. A DRM render node is named renderD<minor>. Exit 1 without an Intel
# node. DRM_CLASS/DEV_DRI: tests only.
set -eu
drm=${DRM_CLASS:-/sys/class/drm}
dev=${DEV_DRI:-/dev/dri}
for d in "$drm"/renderD*; do
  [ "$(cat "$d/device/vendor" 2>/dev/null)" = 0x8086 ] || continue
  name=$(basename "$d")
  [ -e "$dev/$name" ] || continue
  echo "# the Intel render node: /dev/dri/$name"
  echo "INTEL_RENDER_MINOR=${name#renderD}"
  echo "RENDER_GID=$(stat -c %g "$dev/$name")"
  exit 0
done
echo "no Intel (0x8086) render node" >&2
exit 1
