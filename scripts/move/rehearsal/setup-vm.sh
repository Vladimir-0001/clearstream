#!/bin/bash
# Runs inside the rehearsal VM as root. Builds OLD-sim (vda) and NEW-sim's fast drive (vdb).
set -euo pipefail
# It formats /dev/vdb: refuse anywhere but a VM.
systemd-detect-virt -q || { echo "setup-vm.sh: not inside a VM; refusing to format /dev/vdb" >&2; exit 1; }
if ! mountpoint -q /srv/new; then
  blkid /dev/vdb >/dev/null 2>&1 || mkfs.ext4 -q -L newfast /dev/vdb
  mkdir -p /srv/new && mount LABEL=newfast /srv/new
fi
mkdir -p /srv/old/prod /srv/old/vols/config/clearstream /srv/old/vols/data /srv/old/vols/cache/clearstream /srv/old/downloads
# LAN_IP stand-in: dummy interfaces old0/new0; OLD holds 10.99.0.11 first.
ip link show old0 >/dev/null 2>&1 || ip link add old0 type dummy; ip link set old0 up
ip link show new0 >/dev/null 2>&1 || ip link add new0 type dummy; ip link set new0 up
ip -br addr show | grep -q '10.99.0.11/' || ip addr add 10.99.0.11/24 dev old0
# Test clip, then one copy per library row at its real relative path and mtime.
[ -s /root/clip.mkv ] || ffmpeg -loglevel error -f lavfi -i testsrc=size=320x180:rate=24:duration=4 \
  -f lavfi -i sine=frequency=440:duration=4 -c:v libx264 -preset ultrafast -c:a aac -shortest /root/clip.mkv
while IFS=$'\t' read -r mt rel; do
  d="/srv/old/downloads/$rel"; mkdir -p "$(dirname "$d")"
  [ -e "$d" ] || cp /root/clip.mkv "$d"; touch -d "@$mt" "$d"
done < /root/files.tsv
touch /srv/old/downloads/.clearstream-library
chown -R 1000:1000 /srv/old/vols /srv/old/downloads
echo "old files: $(find /srv/old/downloads -type f | wc -l), du: $(du -sh /srv/old/downloads | cut -f1)"
