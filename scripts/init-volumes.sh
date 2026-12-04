#!/usr/bin/env sh
# Create the host volume directories with the right owner, by hand. Day 32: `docker compose up` does this itself (the
# `init` service, app/volumes_init.py), so a new install needs neither; this stays for a host step or an old compose.
# (If Docker creates a missing bind-mount directory itself, it is owned by root and the
# non-root containers cannot write to it.)
set -eu
cd "$(dirname "$0")/.."
[ -f .env ] && set -a && . ./.env && set +a
PUID="${PUID:-1000}"; PGID="${PGID:-1000}"
CONFIG_ROOT="${CONFIG_ROOT:-./volumes/config}"
DATA_ROOT="${DATA_ROOT:-./volumes/data}"
DOWNLOADS_ROOT="${DOWNLOADS_ROOT:-./volumes/downloads}"
CACHE_ROOT="${CACHE_ROOT:-./volumes/cache}"

for d in "$CONFIG_ROOT/clearstream" "$CONFIG_ROOT/qbittorrent" "$CONFIG_ROOT/jellyfin" \
         "$DATA_ROOT" "$DOWNLOADS_ROOT" "$CACHE_ROOT/jellyfin" "$CONFIG_ROOT/tailscale" \
         "$DATA_ROOT/secrets/access/vpn" "$DATA_ROOT/secrets/access/vpn-candidate" \
         "$DATA_ROOT/secrets/access/cloudflare" "$DATA_ROOT/secrets/access/tailscale"; do
  mkdir -p "$d"
done
# Day 31 (docs/CONNECTORS.md): the connectors' secrets. The app writes them; gluetun and the sidecars read them.
chmod 700 "$DATA_ROOT/secrets" "$DATA_ROOT/secrets/access" "$DATA_ROOT/secrets/access/vpn" \
  "$DATA_ROOT/secrets/access/vpn-candidate" "$DATA_ROOT/secrets/access/cloudflare" "$DATA_ROOT/secrets/access/tailscale"
if [ "$(id -u)" = "0" ]; then
  chown -R "$PUID:$PGID" "$CONFIG_ROOT" "$DATA_ROOT" "$DOWNLOADS_ROOT" "$CACHE_ROOT"
else
  echo "Not root: ensure the directories above are owned by $PUID:$PGID (sudo chown -R $PUID:$PGID ...)."
fi
chmod 700 "$CONFIG_ROOT/clearstream"
echo "Volumes ready under: $CONFIG_ROOT $DATA_ROOT $DOWNLOADS_ROOT $CACHE_ROOT"
