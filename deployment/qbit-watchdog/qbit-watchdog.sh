#!/usr/bin/env bash
# Restart qBittorrent (never Gluetun) when its torrent engine has lost the network while the VPN itself works.
#
# Why (2026-11-21): Gluetun restarts its WireGuard tunnel when its health check fails (four times on 11-20/21).
# qBittorrent re-listens on tun0 each time, but after the 22:42 UTC restart libtorrent never found its external
# IP again: 0 DHT nodes and every new torrent stuck in "fetching metadata" for 15 hours, while curl from the same
# container went out through your-provider fine. Changing its bind settings didn't wake it; a container restart did
# (145 DHT nodes and ~5 MB/s within 30 s). docs/OPERATIONS.md "qBittorrent watchdog".
#
# Rule: qBittorrent has 0 DHT nodes and is not "connected", on CHECKS_NEEDED checks in a row (whether or not
# anything is downloading: on 11-21 it wedged again while idle after the 15:32/15:48 tunnel restarts, and the next
# Play would have met a dead client; restarting an idle qBittorrent interrupts nothing, finished films play from disk); and the container's own egress works (only possible through the VPN; day 31). Then restart
# it, at most once per COOLDOWN seconds, and tell the owner. Bitmagnet stays behind your-provider; Gluetun is untouched.
set -euo pipefail
QBIT=${QBIT_CONTAINER:-clearstream-qbittorrent}
APP=${APP_CONTAINER:-clearstream-app}
GLUETUN=${GLUETUN_CONTAINER:-clearstream-gluetun}
CHECKS_NEEDED=${CHECKS_NEEDED:-3}
COOLDOWN=${COOLDOWN:-1800}
# After Gluetun recreates its tunnel (the router moves the host between Wi-Fi radios, docs/VPN-HEALTH.md), act on
# the first bad check once the new tunnel is TUNNEL_SETTLE seconds old, once per tunnel, with a short cooldown floor.
TUNNEL_SETTLE=${TUNNEL_SETTLE:-60}
TUNNEL_COOLDOWN=${TUNNEL_COOLDOWN:-300}
# Any small page that answers over HTTPS from anywhere; fetched from inside qBittorrent's namespace (see below).
EGRESS_URL=${EGRESS_URL:-https://1.1.1.1/cdn-cgi/trace}
PROC_ROOT=${PROC_ROOT:-/proc}  # the host's /proc (tests point it at a fake one)
VPN_INTERFACE=${VPN_INTERFACE:-tun0}  # Gluetun's VPN_INTERFACE, when an install renames it
STATE=${STATE_DIR:-$HOME/.local/state/clearstream}/qbit-watchdog
HERE=$(cd "$(dirname "$0")" && pwd)
NODE=${NODE:-$HOME/.local/bin/node}
mkdir -p "$STATE"
log() { echo "qbit-watchdog: $*"; }
alert() { "$NODE" "$HOME/<private checkout>" "$@" >/dev/null 2>&1 || true; }
# Day 37 (b), one runner: where the host helper runs these rules itself (VPN fixes on), it touches helper-owns in
# this folder every minute. Seeing it fresh, this timer marks deferred (so the helper knows it stood aside) and does
# nothing else. Production's helper has the VPN fixes off, never writes helper-owns, and this timer runs as before.
HELPER_FRESH=${HELPER_FRESH:-180}
if [ -e "$STATE/helper-owns" ]; then
  owned=$(stat -c %Y "$STATE/helper-owns" 2>/dev/null || echo 0)
  age=$(( $(date +%s) - owned ))
  if [ "$age" -ge 0 ] && [ "$age" -le "$HELPER_FRESH" ]; then
    touch "$STATE/deferred"
    echo 0 > "$STATE/bad"  # #541 review 4: no stale count when the helper hands back (Health reads it too)
    log "the host helper runs this watchdog (helper-owns ${age}s old); standing aside"
    exit 0
  fi
fi
# #390 review S1: at most DAY_CAP restarts in any 24 h (a VPN flapping every few minutes would otherwise restart
# qBittorrent hundreds of times a day); past it, one urgent alert and no more restarts until the count falls.
DAY_CAP=${DAY_CAP:-6}
FAIL_ALERT_EVERY=${FAIL_ALERT_EVERY:-21600}
# restart_qbit WORDS: one restart within the day's cap. #390 review S2: last-restart is written only after
# `docker restart` worked; a failed one (Gluetun recreated, so qBittorrent's namespace container is gone) says
# "needs recreating" (at most every FAIL_ALERT_EVERY s) instead of exiting silently under `set -e`.
restart_qbit() {
  local now day
  now=$(date +%s)
  touch "$STATE/restarts"
  awk -v n="$now" '$1 > n - 86400' "$STATE/restarts" > "$STATE/restarts.new" && mv "$STATE/restarts.new" "$STATE/restarts"
  day=$(wc -l < "$STATE/restarts")
  if [ "$day" -ge "$DAY_CAP" ]; then
    log "restarted $day times in 24 h (cap $DAY_CAP); not restarting"
    if [ ! -e "$STATE/capped" ]; then
      touch "$STATE/capped"
      alert --priority 1 --title "Clearstream: qBittorrent keeps losing the network" \
        "The watchdog restarted qBittorrent $day times in 24 h and stopped there. The VPN keeps dropping: check the connection and Settings > Health."
    fi
    return 0
  fi
  rm -f "$STATE/capped"
  if docker restart "$QBIT" >/dev/null 2>&1; then
    echo "$now" > "$STATE/last-restart"; echo "$now" >> "$STATE/restarts"; echo 0 > "$STATE/bad"
    alert --title "Clearstream: qBittorrent restarted" "$1"
    return 0
  fi
  log "docker restart $QBIT failed; it needs recreating"
  if [ $((now - $(cat "$STATE/last-fail-alert" 2>/dev/null || echo 0))) -ge "$FAIL_ALERT_EVERY" ]; then
    echo "$now" > "$STATE/last-fail-alert"
    alert --priority 1 --title "Clearstream: qBittorrent needs recreating" \
      "The watchdog couldn't restart qBittorrent (the VPN container was probably recreated). Run: docker compose up -d qbittorrent"
  fi
  return 1
}

running() { [ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null || true)" = true ]; }
running "$QBIT" && running "$APP" || { log "containers not running; skipping"; echo 0 > "$STATE/bad"; exit 0; }

if ! probe=$(docker exec -i "$APP" python - < "$HERE/probe.py" 2>/dev/null); then
  # Day 31 (OPERATIONS.md "What Clearstream looks after by itself"; the Jetson soak's vpn-drop): when the Gluetun
  # container itself restarts (an update, a crash, a reboot's order), qBittorrent keeps the old container's network
  # namespace, which has no network at all, and nothing ever restarts it (Docker restarts a container that exits, not
  # one that is unhealthy). The sign is exact: Gluetun started after qBittorrent did, and Gluetun is healthy now.
  gstart=$(docker inspect -f '{{.State.StartedAt}}' "$GLUETUN" 2>/dev/null || true)
  qstart=$(docker inspect -f '{{.State.StartedAt}}' "$QBIT" 2>/dev/null || true)
  ghealth=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$GLUETUN" 2>/dev/null || true)
  now=$(date +%s); last=$(cat "$STATE/last-restart" 2>/dev/null || echo 0)
  if [[ $gstart == 20* && $qstart == 20* && $gstart > $qstart && $ghealth == healthy ]] &&
     [ $((now - last)) -ge "$TUNNEL_COOLDOWN" ]; then
    log "qBittorrent is in the network of a Gluetun that has since restarted ($qstart < $gstart); restarting $QBIT"
    restart_qbit "The watchdog restarted qBittorrent: the VPN container restarted and left it with no network. Gluetun untouched." || true
    exit 0
  fi
  log "probe failed (qBittorrent WebUI not answering); leaving it to its own health check"; exit 0
fi
read -r conn dht wanting < <(python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(d["conn"], d["dht"], d["wanting"])' "$probe")
bad=$(cat "$STATE/bad" 2>/dev/null || echo 0)
# Gluetun recreates tun0 on every reconnect, so its interface index identifies the tunnel (read-only, no Gluetun change).
# Day 37: read from the host's /proc, never `docker exec` into Gluetun (#528 m1; the helper's vpn-storm signal does the
# same): Gluetun's PID from docker inspect, /proc/PID/comm must be Gluetun's (a PID from another PID namespace, as under
# Docker-in-Docker, reads as no tunnel), and /proc/PID/net/igmp lists its namespace's interfaces by index. The number is
# the same one /sys/class/net/tun0/ifindex gave inside Gluetun (checked on production: 3), so the state files carry over.
now=$(date +%s)
tun_index() {
  local pid
  pid=$(docker inspect -f '{{.State.Pid}}' "$GLUETUN" 2>/dev/null || true)
  [[ $pid =~ ^[1-9][0-9]*$ ]] || { echo none; return; }
  case "$(cat "$PROC_ROOT/$pid/comm" 2>/dev/null || true)" in gluetun*) ;; *) echo none; return ;; esac
  [ -r "$PROC_ROOT/$pid/net/igmp" ] || { echo none; return; }
  awk -v dev="$VPN_INTERFACE" '$2 == dev || $2 == dev ":" { print $1; found = 1; exit } END { if (!found) print "none" }' \
    "$PROC_ROOT/$pid/net/igmp" 2>/dev/null || true  # #542 review 1: Gluetun gone mid-read must not fail the unit
}
tun=$(tun_index); tun=${tun:-none}
# First run (a fresh install, or the state of an install before this rule): the tunnel already up is not new. The
# install step seeds tun-handled the same way (docs/OPERATIONS.md "qBittorrent watchdog"); without it, the minute
# after an install or deploy would count the current tunnel as a change and restart qBittorrent on one bad check.
if [ "$tun" != none ] && [ ! -s "$STATE/tun-handled" ]; then  # missing or empty
  echo "$tun" > "$STATE/tun-handled"
fi
if [ "$tun" != "$(cat "$STATE/tun" 2>/dev/null || true)" ]; then
  echo "$tun" > "$STATE/tun"; echo "$now" > "$STATE/tun-since"
  [ "$tun" = none ] || log "new VPN tunnel (tun0 index $tun)"
fi
new_tunnel=false
if [ "$tun" != none ] && [ "$tun" != "$(cat "$STATE/tun-handled" 2>/dev/null || true)" ]    && [ $((now - $(cat "$STATE/tun-since" 2>/dev/null || echo "$now"))) -ge "$TUNNEL_SETTLE" ]; then
  new_tunnel=true
fi
if [ "$dht" -gt 0 ] || [ "$conn" = connected ]; then
  [ "$bad" -eq 0 ] || log "healthy again ($probe)"
  echo 0 > "$STATE/bad"; exit 0
fi
bad=$((bad + 1)); echo "$bad" > "$STATE/bad"
log "no network in qBittorrent ($bad/$CHECKS_NEEDED): $probe"
if $new_tunnel; then COOLDOWN=$TUNNEL_COOLDOWN; else [ "$bad" -ge "$CHECKS_NEEDED" ] || exit 0; fi

# Only when the VPN path itself works: then the fault is qBittorrent's, and a restart can't send traffic outside it.
# Day 31 (OPERATIONS.md "What Clearstream looks after by itself"): any provider, not only your-provider. qBittorrent lives
# in Gluetun's network namespace behind its firewall (the kill switch), so an answer from the internet inside
# qBittorrent's container can only have come through the tunnel. Before, the check asked am.i.your-provider.net, so with
# any other provider (Settings → Connectors' own VPN) a wedged qBittorrent was never restarted.
code=$(docker exec "$QBIT" curl -s -m 10 -o /dev/null -w '%{http_code}' "$EGRESS_URL" 2>/dev/null || true)
case "$code" in
  2??|3??) ;;
  *) log "no way out through the VPN (HTTP ${code:-none}); not restarting (Gluetun's own recovery handles the tunnel)"
     exit 0 ;;
esac
last=$(cat "$STATE/last-restart" 2>/dev/null || echo 0)
if [ $((now - last)) -lt "$COOLDOWN" ]; then
  log "restarted $((now - last)) s ago; waiting for the cooldown"; exit 0
fi
log "restarting $QBIT"
if restart_qbit "The watchdog restarted qBittorrent: it had 0 DHT nodes and no connection while the VPN worked, so downloads were stuck. Gluetun untouched."; then
  # #542 review 2: never `none`, or the next real reading would count as a new tunnel
  [ "$tun" = none ] || echo "$tun" > "$STATE/tun-handled"
fi
