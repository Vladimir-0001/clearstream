#!/usr/bin/env bash
# Day 32, round 2 of the stranger walkthrough (docs/SOURCES.md "Day 32, round 2: the real no-VPN install"): start the
# real compose with no VPN, as a stranger's `docker compose up -d --build`, and ask it what a stranger sees
# (scripts/ootb/no_vpn_probe.py). For a test host (the Jetson) ONLY: it refuses any host with Clearstream running.
#
#   scripts/ootb/no-vpn-compose.sh [--dry-run] TREE   # TREE: a fresh copy of clearstream-nas (git archive), under /storage
#
# Refuses (exit 4, every reason printed) before it touches anything (#412 review B1: the repo's compose project is
# production's own name, `clearstream`, on the owner's desktop): a container of compose project clearstream (or of a
# left-over clearstream-ootb), any container named clearstream-*, a compose config file under a .config/clearstream
# folder, a clearstream-nas:before-* image tag (production's deploy backups), the owner's server (nas) or
# /home/user/.config/clearstream. --dry-run stops after these checks and says what it would run.
#
# What it does to the host, all undone on exit (trap):
# - compose runs as its own project, `-p clearstream-ootb`, so a clash fails instead of adopting containers;
# - every service capped at 4 GB, through a second compose file in a temporary folder (none left in TREE);
# - the project's Docker networks cut off from the tailnet (100.64.0.0/10, tailscale0) and the LAN (10.0.0.0/8,
#   192.168.0.0/16) before any container starts: `up --no-start` makes the networks, the rules go in, then `up -d`.
#   Rules through a NET_ADMIN helper container (iptables-legacy, as the Jetson's host uses), at FORWARD/INPUT 1, ahead
#   of tailscale's ts-forward ACCEPT;
# - the shared image tag clearstream-nas:local is kept as clearstream-nas:ootb-backup and put back afterwards;
# - `down -v` of its own project at the end (TREE's volumes go too).
# Prints the probe's JSON, the app's log lines about the download client, and "RESULT pass|fail".
set -euo pipefail

DRY=0
[ "${1:-}" = --dry-run ] && { DRY=1; shift; }
TREE=$(cd "${1:?usage: no-vpn-compose.sh [--dry-run] TREE}" && pwd)
HERE=$(cd "$(dirname "$0")" && pwd)
PROJECT=clearstream-ootb
GUARD=cs-ootb-guard
TAG=clearstream-nas:local
BACKUP=clearstream-nas:ootb-backup
SWEEPS=${SWEEPS:-150}  # seconds the app runs with downloads off before its log is read (2+ background sweep rounds)
RULES=()
cd "$TREE"
[ -f docker-compose.yml ] && grep -q '^name: clearstream$' docker-compose.yml || { echo "not a clearstream tree: $TREE" >&2; exit 2; }
[ ! -e volumes/data/secrets/access/vpn/gluetun.env ] || { echo "TREE has a gluetun.env: not a no-VPN install" >&2; exit 2; }

# --- never on a host that runs Clearstream (#412 review B1) ------------------------------------------------------
why=()
while IFS='|' read -r name project files; do
  [ -n "$name" ] || continue
  case "$project" in clearstream|"$PROJECT") why+=("container $name belongs to compose project $project");; esac
  case "$name" in clearstream-*) why+=("a container named $name exists (the compose file's container names would clash)");; esac
  case "$files" in */.config/clearstream*) why+=("container $name runs from $files");; esac
done < <(docker ps -a --format '{{.Names}}|{{.Label "com.docker.compose.project"}}|{{.Label "com.docker.compose.project.config_files"}}')
while read -r image; do
  case "$image" in clearstream-nas:before-*) why+=("image $image is a production deploy backup"); break;; esac
done < <(docker images --format '{{.Repository}}:{{.Tag}}')
case "$(uname -n)" in nas|nas) why+=("$(uname -n) is the owner's server");; esac
[ ! -e /home/user/.config/clearstream ] || why+=("/home/user/.config/clearstream exists (production's compose)")
# The run uses TREE's own folders and defaults (the #412 follow-up): a DATA_ROOT, CONFIG_ROOT, … in the environment or a
# TREE/.env could point its volumes, binds or ports at someone's real install. TZ, PUID and PGID change nothing of that.
# Every COMPOSE_* Compose reads (#416 review S1: COMPOSE_ENV_FILES names env files anywhere, so it could point the binds
# at a real install; COMPOSE_PROFILES changes what runs).
for var in $(grep -oE '\$\{[A-Za-z_][A-Za-z0-9_]*' docker-compose.yml | cut -c3- | sort -u) $(compgen -v COMPOSE_ || true); do
  case "$var" in TZ|PUID|PGID) continue;; esac
  [ -z "${!var+set}" ] || why+=("$var is set in the environment: the run uses TREE's own defaults (unset it)")
done
[ ! -e .env ] || why+=("TREE has a .env, which could point the volumes elsewhere (a fresh clone has none)")
if [ "${#why[@]}" -gt 0 ]; then
  echo "refused: this host runs Clearstream; use a test host (the Jetson). Why:" >&2
  printf '  - %s\n' "${why[@]}" >&2
  exit 4
fi
if [ "$DRY" = 1 ]; then
  echo "dry run: no Clearstream here; would run: docker compose -p $PROJECT -f docker-compose.yml -f CAPS build/up in $TREE"
  exit 0
fi

# The temporary folder for the caps (and the probe's answer), made and checked before any trap: the trap removes this
# exact folder and nothing else (the #412 follow-up: with CAPS=$(mktemp -d)/caps.yml after the trap, a failed mktemp
# left CAPS as "/caps.yml", and the trap's rm -r of its dirname was "/").
TMPBASE=${TMPDIR:-/tmp}
case "$TMPBASE" in /?*) TMPBASE=${TMPBASE%/};; *) echo "TMPDIR must be an absolute folder, not '$TMPBASE'" >&2; exit 5;; esac
WORK=$(mktemp -d "$TMPBASE/clearstream-ootb.XXXXXXXX") || { echo "mktemp failed: nothing was started" >&2; exit 5; }
case "$WORK" in
  "$TMPBASE"/clearstream-ootb.????????) ;;
  *) echo "mktemp gave '$WORK', not a folder under $TMPBASE: nothing was started" >&2; exit 5;;
esac
[ -d "$WORK" ] && [ ! -L "$WORK" ] || { echo "'$WORK' isn't a plain folder: nothing was started" >&2; exit 5; }
CAPS=$WORK/caps.yml

dc() { docker compose -p "$PROJECT" -f docker-compose.yml -f "$CAPS" "$@"; }
ipt() { docker exec "$GUARD" "$@"; }
cleanup() {
  set +e
  dc --profile vpn down -v --remove-orphans >/dev/null 2>&1  # its own project only
  rm -rf -- "$WORK"  # the checked folder above, never a path built here
  for r in "${RULES[@]}"; do ipt ${r%% *} -D ${r#* } 2>/dev/null; done
  docker rm -f "$GUARD" >/dev/null 2>&1
  if docker image inspect "$BACKUP" >/dev/null 2>&1; then
    built=$(docker image inspect -f '{{.Id}}' "$TAG" 2>/dev/null)
    docker tag "$BACKUP" "$TAG" && docker rmi "$BACKUP" >/dev/null
    [ -n "$built" ] && [ "$built" != "$(docker image inspect -f '{{.Id}}' "$TAG")" ] && docker rmi "$built" >/dev/null 2>&1
  fi
  echo "cleanup: compose down, ${#RULES[@]} guard rules removed, $TAG restored"
}
trap cleanup EXIT

if docker image inspect "$TAG" >/dev/null 2>&1; then docker tag "$TAG" "$BACKUP"; fi

cat > "$CAPS" <<'EOF'
# Test harness only (scripts/ootb/no-vpn-compose.sh): 4 GB caps for every service. Nothing else.
services:
  init: {mem_limit: 4g, memswap_limit: 4g}
  app: {mem_limit: 4g, memswap_limit: 4g}
  gluetun: {mem_limit: 4g, memswap_limit: 4g}
EOF

docker rm -f "$GUARD" >/dev/null 2>&1 || true
docker run -d --name "$GUARD" --net=host --cap-add NET_ADMIN --cap-add NET_RAW --memory 64m --memory-swap 64m alpine:3 \
  sh -c 'apk add -q iptables iptables-legacy && touch /ready && exec sleep infinity' >/dev/null
for _ in $(seq 60); do docker exec "$GUARD" test -f /ready 2>/dev/null && break; sleep 1; done
docker exec "$GUARD" test -f /ready

dc build -q app
dc up --no-start
nets=$(docker network ls -q --filter label=com.docker.compose.project=$PROJECT)
[ -n "$nets" ] || { echo "no $PROJECT networks to guard" >&2; exit 3; }
for id in $nets; do
  br=br-${id:0:12}
  for r in "iptables-legacy FORWARD 1 -i $br -o tailscale0 -j REJECT" "iptables-legacy FORWARD 1 -i $br -d 100.64.0.0/10 -j REJECT" \
           "iptables-legacy FORWARD 1 -i $br -d 10.0.0.0/8 -j REJECT" "iptables-legacy FORWARD 1 -i $br -d 192.168.0.0/16 -j REJECT" \
           "iptables-legacy INPUT 1 -i $br -d 100.64.0.0/10 -j REJECT" "iptables-legacy INPUT 1 -i $br -d 10.0.0.0/8 -j REJECT" \
           "ip6tables-legacy FORWARD 1 -i $br -o tailscale0 -j REJECT"; do
    set -- $r
    ipt "$1" -I "${@:2}"
    RULES+=("$1 ${*:2:1} ${*:4}")  # the same rule, for -D (without the position)
  done
done
echo "guard: ${#RULES[@]} rules on $(echo $nets | wc -w) networks"

dc up -d
start=$(date +%s)
dc exec -T app python - < "$HERE/no_vpn_probe.py" | tee "$WORK/probe.json" || true
left=$(( SWEEPS - ($(date +%s) - start) )); [ "$left" -le 0 ] || sleep "$left"
dc ps --format '{{.Service}} {{.Status}}'
log=$(dc logs --no-log-prefix app 2>&1)
tracebacks=$(grep -c '"msg": "forced-copy sweep failed"' <<<"$log" || true)
away=$(grep -c "download client isn't answering" <<<"$log" || true)
grep -E "download client|qbittorrent unavailable|sweep failed" <<<"$log" | cut -c1-220 || true
echo "sweep tracebacks: $tracebacks, away notes: $away, ran $(( $(date +%s) - start )) s"
if grep -q '^{"ok": true' "$WORK/probe.json" && [ "$tracebacks" -eq 0 ] && [ "$away" -le 1 ]; then echo "RESULT pass"; else echo "RESULT fail"; exit 1; fi
