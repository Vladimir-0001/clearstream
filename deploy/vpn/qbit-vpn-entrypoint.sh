#!/bin/sh
# Copy to ${VPN_CONFIG_DIR}/qbit-vpn-entrypoint.sh. qBittorrent starts only once the tunnel interface exists,
# so it never comes up bound to a missing tun0. Then the image's normal entrypoint runs.
i=0
while ! ip link show tun0 >/dev/null 2>&1; do
  i=$((i + 1))
  [ "$i" -gt 120 ] && { echo "tun0 did not appear in 120 s" >&2; exit 1; }
  sleep 1
done
exec /entrypoint.sh "$@"
