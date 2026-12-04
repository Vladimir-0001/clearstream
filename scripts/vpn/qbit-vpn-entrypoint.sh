#!/bin/sh
# qBittorrent's entrypoint (docker-compose.yml). Compose already starts it only after gluetun reports healthy; this
# also waits for the tunnel's interface, so qBittorrent never comes up bound to a missing one. Then the image's own
# entrypoint runs. gluetun names the interface tun0 for WireGuard and OpenVPN alike.
i=0
while ! ip link show tun0 >/dev/null 2>&1; do
  i=$((i + 1))
  if [ "$i" -gt 120 ]; then
    echo "clearstream: the VPN tunnel (tun0) did not appear in 120 s; qBittorrent not started" >&2
    exit 1
  fi
  sleep 1
done
exec /entrypoint.sh "$@"
