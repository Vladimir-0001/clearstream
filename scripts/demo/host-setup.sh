#!/usr/bin/env bash
# The one command that makes a blank Ubuntu 26.04 host (1 CPU, 4 GB) Static's public host: the website and the demo
# (docs/PUBLIC-HOST.md). Runs here, on the PC with the image and the films; safe to run again any time.
#
#   host-setup.sh ADDRESS --domain DOMAIN [--site-only] [--image clearstream-nas:demo-SHA7] [--lead THREAD]
#
#   ADDRESS      the host's IP; root signs in with DEMO_SSH_KEY (~/.ssh/id_ed25519), port DEMO_SSH_PORT (22)
#   --domain     DOMAIN gets the website, demo.DOMAIN the demo. Before both names lead to the host, all but the
#                certificate is done; run it again later
#   --site-only  the website without the demo, or a new version of the website alone (two minutes)
#   --image      from scripts/demo/image.sh (built from the public tree); default: the image the demo on this PC runs
#   --lead       the T3 thread the uptime check writes to; with it the check starts, for each door that is open
#
# Nothing is shown to the world until its door is open: host.sh door site|demo open, on the host.
# The host gets the website, the image, the films, the demo files and the demo account. No other password, address
# or key. Films and image go up at DEMO_UPLOAD_KBPS (1500 KB/s, a third of the home's upload); ~35 min the first time.
set -Eeuo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TREE="$(cd "$HERE/../.." && pwd)"
CONF=${DEMO_CONF:-$HOME/.config/clearstream-demo}
SEED=${DEMO_SEED:-$HOME/.local/share/clearstream-demo/seed}
KEY=${DEMO_SSH_KEY:-$HOME/.ssh/id_ed25519}
RATE=${DEMO_UPLOAD_KBPS:-1500}
THERE=/home/static
say() { echo "setup: $*" >&2; }
die() { say "$*"; exit 1; }

address=${1:-}; [[ -n "$address" && "$address" != -* ]] || { sed -n '2,19p' "$0" >&2; exit 2; }
shift
domain='' image='' lead='' site_only=0
while (( $# )); do
  case "$1" in
    --domain) domain=${2:?}; shift 2 ;;
    --site-only) site_only=1; shift ;;
    --image) image=${2:?}; shift 2 ;;
    --lead) lead=${2:?}; shift 2 ;;
    *) die "unknown: $1" ;;
  esac
done
[[ -n "$domain" ]] || die "--domain is missing"
website=${DEMO_WEBSITE:-$TREE/../oss-site}
[[ -s "$website/publish.py" ]] || die "no website at $website"
[[ -f "$KEY" ]] || die "no login key at $KEY"
if (( ! site_only )); then
  [[ -n "$image" ]] || image=$(sed -n 's/^DEMO_IMAGE=//p' "$CONF/.env" 2>/dev/null | tail -1)
  [[ "$image" == clearstream-nas:demo-* ]] || die "no demo image: --image clearstream-nas:demo-SHA7"
  [[ -s "$CONF/credentials" ]] || die "no demo account in $CONF/credentials (demo.sh env makes it)"
  [[ -s "$SEED/art/index.json" ]] || die "no films at $SEED (seed.py makes them)"
fi

work=$(mktemp -d)
ssh_cmd=(ssh -i "$KEY" -p "${DEMO_SSH_PORT:-22}" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=10
  -o ServerAliveInterval=15 -o StrictHostKeyChecking=accept-new -o "UserKnownHostsFile=${DEMO_KNOWN_HOSTS:-$CONF/known_hosts}"
  -o ControlMaster=auto -o "ControlPath=$work/ssh" -o ControlPersist=60)
host() { "${ssh_cmd[@]}" "root@$address" "$@"; }
# Bytes to the host, slowly and from where it stopped last time.
send() { rsync --partial --bwlimit="$RATE" -e "${ssh_cmd[*]}" "$@"; }
trap 'host -O exit 2>/dev/null || true; rm -rf -- "$work"' EXIT

host true || die "can't sign in to root@$address with $KEY"
if (( ! site_only )); then
  # Built on this PC and sent, or built on the host already (image.sh with DOCKER_HOST).
  label="docker image inspect -f '{{index .Config.Labels \"static.demo.public\"}}' $image 2>/dev/null"
  id=$(docker image inspect -f '{{.Id}}' "$image" 2>/dev/null || true)
  public=$(if [[ -n "$id" ]]; then bash -c "$label"; else host "$label" || true; fi)
  # An ordinary build carries the private notes in the source's comments; only image.sh's build is fit for strangers.
  [[ "$public" == 1 ]] || die "no $image built from the public tree, here or on the host: scripts/demo/image.sh makes one"
fi
say "1/6 the website and this tree's demo files"
python3 -B "$website/publish.py" "$work/site"
tar -c --exclude=scripts/demo/art --exclude=__pycache__ -C "$TREE" scripts/demo deployment/demo -C "$work" site |
  host 'rm -rf /root/static-demo.new && mkdir -m 0700 /root/static-demo.new && tar -x --no-same-owner -C /root/static-demo.new &&
        rm -rf /root/static-demo && mv /root/static-demo.new /root/static-demo'
on_host() { host /root/static-demo/scripts/demo/host.sh "$@"; }

say "2/6 updates, firewall, login, Docker"
on_host base

say "3/6 the website and the certificate"
rc=0; host "ACME_SERVER='${ACME_SERVER:-}' REQUESTS_CA_BUNDLE='${ACME_CA:-}' /root/static-demo/scripts/demo/host.sh front $domain" || rc=$?
(( rc == 0 || rc == 3 )) || die "the web server or its certificate failed"

if (( ! site_only )); then
  say "4/6 the image $image"
  # Docker versions name the same image differently, so the host keeps a note of what this PC calls it.
  if [[ -n "$id" ]] && ! host "docker image inspect $image >/dev/null 2>&1 && grep -qxF $id /root/static-demo-image.id"; then
    docker save "$image" | zstd -q -T4 -10 -o "$work/image.tar.zst"
    send "$work/image.tar.zst" "root@$address:/root/static-demo-image.tar.zst"
    host "zstd -dc /root/static-demo-image.tar.zst | docker load -q && rm -f /root/static-demo-image.tar.zst && echo $id > /root/static-demo-image.id" >&2
  fi

  say "5/6 the films ($(du -sh "$SEED" | cut -f1)) and the demo account"
  send -rt --delete --chmod=D755,F644 "$SEED/" "root@$address:$THERE/.local/share/clearstream-demo/seed/"
  send --chmod=F600 "$CONF/credentials" "root@$address:$THERE/.config/clearstream-demo/credentials"

  say "6/6 the demo"
  on_host demo "$image" "https://demo.$domain"
fi

if host test -e /var/run/reboot-required; then
  say "an update needs a restart: restarting the host now"
  boot=$(host cat /proc/sys/kernel/random/boot_id)
  host systemctl reboot || true
  host -O exit 2>/dev/null || true
  for (( i = 0; i < 60; i++ )); do
    sleep 5
    now=$(host cat /proc/sys/kernel/random/boot_id 2>/dev/null || true)
    [[ -z "$now" || "$now" == "$boot" ]] || break
  done
  [[ -n "$now" && "$now" != "$boot" ]] || die "the host didn't come back in 5 minutes"
  (( site_only )) || for (( i = 0; i < 36; i++ )); do host curl -fsS -m 5 http://127.0.0.1:8080/healthz >/dev/null 2>&1 && break; sleep 5; done
fi
on_host check

if (( rc == 3 )); then
  say "done, but no certificate yet: point $domain and demo.$domain at $address, then run this again"
elif [[ -n "$lead" ]]; then
  doors=$(host 'ls /srv/static-demo-doors')
  # shellcheck disable=SC2086
  [[ -z "$doors" ]] && say "done. Both doors are closed: nothing to watch yet" || "$HERE/watch.sh" install "$domain" "$lead" $doors
else
  say "done. Doors: host.sh door site|demo open, on the host. Then the uptime check: this again with --lead THREAD"
fi
