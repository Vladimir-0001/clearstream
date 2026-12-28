#!/usr/bin/env bash
# The uptime check of Static's public host (docs/PUBLIC-HOST.md). Runs on the PC, not on the
# host: a host that is down can't say so.
#
#   watch.sh install DOMAIN THREAD site|demo...   check these every 5 minutes; THREAD is the T3 thread that hears of it
#   watch.sh check                               one check (the timer runs this)
#   watch.sh remove                              stop checking
#
# Two failed checks in a row are news, once: a message in THREAD, or a phone alert if that fails. So is the recovery.
# When this PC itself is offline, it says nothing.
set -Eeuo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONF=${DEMO_CONF:-$HOME/.config/clearstream-demo}
SHARE=${DEMO_SHARE:-$HOME/.local/share/clearstream-demo}
STATE=$SHARE/watch.state     # failed checks in a row, and "told" once the lead knows
UNITS=$HOME/.config/systemd/user
ONLINE=${DEMO_WATCH_ONLINE:-https://captive.apple.com/hotspot-detect.html}
setting() { sed -n "s/^$1=//p" "$CONF/watch.env" 2>/dev/null | tail -1; }

tell() {  # TEXT
  local thread; thread=$(setting THREAD)
  if [[ -n "$thread" ]] && printf '%s\n' "$1" | timeout 60 "${T3:-$HOME/.local/bin/t3}" thread send "$thread" - >/dev/null 2>&1; then
    return 0
  fi
  "$HOME/.local/bin/node" "$HOME/<private checkout>" --title "Static demo" "$1" >/dev/null
}

faults() {  # one line for each thing that is wrong
  local domain=$1 door url want end
  while read -r door url want; do
    [[ " $2 " == *" $door "* ]] || continue
    curl -fsS -m 20 "$url" 2>/dev/null | grep -q -- "$want" || echo "$url doesn't answer"
  done <<LIST
demo https://demo.$domain/healthz .
site https://$domain/ </html>
site https://$domain/privacy </html>
site https://$domain/support </html>
LIST
  end=$(curl -sv -m 20 -o /dev/null "https://$domain/" 2>&1 | sed -n 's/^\*  *expire date: //p')
  [[ -z "$end" ]] || (( $(date -d "$end" +%s) - $(date +%s) > 14 * 86400 )) || echo "the certificate runs out on $end"
}

cmd_check() {
  local domain wrong n=0 told=''
  domain=$(setting DOMAIN)
  [[ -n "$domain" ]] || { echo "not set up: watch.sh install DOMAIN THREAD" >&2; return 1; }
  [[ ! -f "$STATE" ]] || read -r n told < "$STATE" || true
  wrong=$(faults "$domain" "$(setting DOORS)")
  if [[ -z "$wrong" ]]; then
    [[ "$told" != told ]] || tell "$domain is fine again: all pages answer." || return 1
    echo 0 > "$STATE"
    echo "fine"
    return 0
  fi
  curl -fsS -m 20 -o /dev/null "$ONLINE" 2>/dev/null || { echo "this PC is offline: no verdict"; return 0; }
  n=$(( n + 1 ))
  echo "$wrong"
  if (( n >= 2 )) && [[ "$told" != told ]]; then
    tell "$domain has a problem ($n checks in a row): $(paste -sd ';' <<< "$wrong" | sed 's/;/; /g'). Look: ssh to the host, then scripts/demo/host.sh check. docs/PUBLIC-HOST.md." &&
      told=told
  fi
  echo "$n $told" > "$STATE"
}

cmd_install() {
  local domain=${1:?install DOMAIN THREAD site|demo...} thread=${2:?install DOMAIN THREAD site|demo...}
  shift 2; (( $# )) || { echo "watch what? site, demo or both" >&2; return 2; }
  mkdir -p "$CONF" "$SHARE/bin" "$UNITS"
  (umask 077; printf 'DOMAIN=%s\nTHREAD=%s\nDOORS=%s\n' "$domain" "$thread" "$*" > "$CONF/watch.env")
  install -m 0755 "$HERE/watch.sh" "$SHARE/bin/watch.sh"
  install -m 0644 "$HERE/../../deployment/demo/host/"clearstream-demo-watch.{service,timer} "$UNITS/"
  systemctl --user daemon-reload
  systemctl --user enable -q --now clearstream-demo-watch.timer
  echo "watching $domain ($*) every 5 minutes"
}

case "${1:-}" in
  install) shift; cmd_install "$@" ;;
  check) cmd_check ;;
  remove) systemctl --user disable -q --now clearstream-demo-watch.timer ;;
  *) sed -n '2,11p' "$0" >&2; exit 2 ;;
esac
