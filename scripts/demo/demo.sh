#!/usr/bin/env bash
# Static's App Store review demo, the instance (docs/APP-STORE-DEMO.md).
#
#   demo.sh install            copy this tree's demo files to ~/.local/share/clearstream-demo/bin and
#                              ~/.config/clearstream-demo, install the systemd user units (nothing enabled or started)
#   demo.sh env [IMAGE]        write ~/.config/clearstream-demo/.env, demo.env (a fresh administrator hash) and, once,
#                              the demo account's credentials (0600; never printed). DEMO_ORIGIN=https://HOST in front
#                              sets the public address, DEMO_ORIGIN= takes it away; without it the old one stays.
#                              DEMO_CPUS, DEMO_MEMORY, DEMO_HLS_SIZE, DEMO_CACHE_SIZE: a small host's limits (host.sh)
#   demo.sh up                 start the demo (a reset first if it has no database)
#   demo.sh reset              the nightly reset: stop, a new empty database with only the demo account, start
#   demo.sh deploy IMAGE       switch to IMAGE (clearstream-nas:demo-<sha7>), then reset
#   demo.sh down               stop and remove the demo's containers and networks (its seed and settings stay)
#   demo.sh status             image, health, port, public address, seed, data size
#
# Never touches production's or beta's containers, Compose files, networks, .env files or databases: the demo has its
# own Compose project (clearstream-demo), its own two networks and its own folders, and reads nothing of theirs.
set -Eeuo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONF=${DEMO_CONF:-$HOME/.config/clearstream-demo}
SHARE=${DEMO_SHARE:-$HOME/.local/share/clearstream-demo}
SEED=${DEMO_SEED:-$SHARE/seed}
ROOT=${DEMO_ROOT:-$SHARE/state}          # the demo's /config and /data; a reset empties exactly these two
CREDENTIALS=$CONF/credentials            # username=, password= (0600, outside Git; the ASC review notes carry them)
CONTAINER=clearstream-demo
DOCKER_WAIT=${DEMO_DOCKER_WAIT:-120}
HEALTH_WAIT=${DEMO_HEALTH_WAIT:-240}     # seconds: the first start indexes the films and makes every poster
FILMS=13 TITLES=11                       # app/demofilms.py FILES (films and episodes) and TITLES
umask 077

compose() { docker compose --project-directory "$CONF" -f "$CONF/docker-compose.yml" "$@"; }
say() { echo "demo: $*" >&2; }
setting() { [[ -f "$CONF/.env" ]] && sed -n "s/^$1=//p" "$CONF/.env" | tail -1 || true; }
image() { setting DEMO_IMAGE; }
origin() { setting DEMO_ORIGIN; }

guard_image() {  # only a demo build of a tree that has the demo setting (app/demo.py)
  [[ "$1" == clearstream-nas:demo-* ]] || { say "refusing $1: the demo runs clearstream-nas:demo-* builds only"; return 1; }
  docker run --rm --network none --entrypoint grep "$1" -q demo_seed_dir /srv/app/config.py ||
    { say "refusing $1: it has no CLEARSTREAM_DEMO, so it would be a whole Static server on the internet"; return 1; }
}

guard_seed() {  # the films, their details and pictures, all there (scripts/demo/seed.py)
  local films metas
  films=$(find "$SEED/free-films" -name '*.mp4' -type f 2>/dev/null | wc -l)
  metas=$(find "$SEED/meta" -maxdepth 1 -name 'tt*.json' -type f 2>/dev/null | wc -l)
  [[ -f "$SEED/art/index.json" && "$films" -ge "$FILMS" && "$metas" -ge "$TITLES" ]] ||
    { say "the seed at $SEED is incomplete ($films films, $metas details): run scripts/demo/seed.py"; return 1; }
}

guard_root() {  # a reset deletes $ROOT/config and $ROOT/data: only this exact, real folder
  [[ "$ROOT" == "$SHARE/state" && "${ROOT##*/}" == state && "${SHARE##*/}" == clearstream-demo ]] ||
    { say "refusing $ROOT: not $SHARE/state"; return 1; }
  if [[ -e "$ROOT" || -L "$ROOT" ]]; then
    [[ ! -L "$ROOT" && "$(realpath -e -- "$ROOT")" == "$ROOT" && "$(stat -c %u -- "$ROOT")" == "$(id -u)" ]] ||
      { say "refusing $ROOT: not a real folder of $(id -un)'s"; return 1; }
  fi
}

wait_docker() {
  local i
  for (( i = 0; i < DOCKER_WAIT; i++ )); do docker info >/dev/null 2>&1 && return 0; sleep 1; done
  say "docker not answering after ${DOCKER_WAIT} s"; return 1
}

wait_healthy() {
  local i
  for (( i = 0; i < HEALTH_WAIT; i += 2 )); do
    [[ "$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$CONTAINER" 2>/dev/null)" == healthy ]] &&
      return 0
    sleep 2
  done
  say "the demo is not healthy after ${HEALTH_WAIT} s"; return 1
}

cmd_install() {
  local tree; tree="$(cd "$HERE/../.." && pwd)"
  mkdir -p "$CONF" "$SHARE/bin" "$HOME/.config/systemd/user"
  chmod 0700 "$CONF"
  install -m 0755 "$HERE/demo.sh" "$SHARE/bin/"
  install -m 0644 "$HERE/accounts.py" "$SHARE/bin/"  # seed.py runs from the repo, with its art/
  install -m 0600 "$tree/deployment/demo/docker-compose.yml" "$CONF/docker-compose.yml"
  install -m 0644 "$tree/deployment/demo/door.conf" "$CONF/door.conf"  # nginx (uid 101) reads it; no secret in it
  for unit in clearstream-demo.service clearstream-demo-reset.service clearstream-demo-reset.timer clearstream-demo-tunnel.service; do
    install -m 0644 "$tree/deployment/demo/$unit" "$HOME/.config/systemd/user/$unit"
  done
  systemctl --user daemon-reload
  say "installed from $tree (enable: systemctl --user enable --now clearstream-demo.service clearstream-demo-reset.timer)"
}

cmd_env() {
  mkdir -p "$CONF"
  local img=${1:-$(image)}
  [[ -n "$img" ]] || { say "env needs an IMAGE the first time"; return 1; }
  guard_image "$img"
  local port=${DEMO_PORT:-}  # a host of its own has no App Directory
  [[ -n "$port" ]] || port=$("${APPDIR:-$HOME/.local/bin/appdir}" port clearstream-demo 2>/dev/null)
  [[ "$port" =~ ^[0-9]+$ ]] || { say "appdir port clearstream-demo failed"; return 1; }
  local origin=${DEMO_ORIGIN-$(origin)}
  [[ -z "$origin" || "$origin" =~ ^https://[a-z0-9.-]+$ ]] ||
    { say "DEMO_ORIGIN must look like https://demo.example.com (https, no path)"; return 1; }
  printf 'DEMO_IMAGE=%s\nDEMO_PORT=%s\nDEMO_ROOT=%s\nDEMO_SEED=%s\nDEMO_ORIGIN=%s\n' \
    "$img" "$port" "$ROOT" "$SEED" "$origin" > "$CONF/.env.new"
  local name value  # a small host's limits stay until they are changed; docker-compose.yml has the usual ones
  for name in DEMO_CPUS DEMO_MEMORY DEMO_HLS_SIZE DEMO_CACHE_SIZE; do
    value=${!name:-$(setting "$name")}
    [[ -z "$value" ]] || echo "$name=$value" >> "$CONF/.env.new"
  done
  mv "$CONF/.env.new" "$CONF/.env"
  # The administrator: a hash of a random password that is never written anywhere. Nobody signs in as it.
  local hash
  hash=$(docker run --rm --network none --entrypoint python "$img" -c \
    'import secrets; from app.security import hash_password; print(hash_password(secrets.token_urlsafe(32)))')
  [[ "$hash" == scrypt\$* ]] || { say "couldn't make the administrator's hash"; return 1; }
  printf "CLEARSTREAM_ADMIN_USERNAME=owner\nCLEARSTREAM_ADMIN_PASSWORD_HASH='%s'\n" "$hash" > "$CONF/demo.env.new"
  chmod 0600 "$CONF/demo.env.new"
  mv "$CONF/demo.env.new" "$CONF/demo.env"
  if [[ ! -s "$CREDENTIALS" ]]; then  # once: the review notes carry it, so it stays the same across resets
    local password; password=$(python3 -c 'import secrets; print("demo-" + secrets.token_hex(5))')
    printf 'username=demo\npassword=%s\n' "$password" > "$CREDENTIALS.new"
    chmod 0600 "$CREDENTIALS.new"
    mv "$CREDENTIALS.new" "$CREDENTIALS"
    say "made the demo account's credentials in $CREDENTIALS (0600)"
  fi
  chmod 0600 "$CREDENTIALS"
  say "wrote $CONF/.env (port $port, public address: ${origin:-none}) and demo.env; demo.sh up applies it"
}

cmd_reset() {
  local img; img=$(image)
  guard_image "$img"
  guard_seed
  guard_root
  [[ -s "$CREDENTIALS" ]] || { say "no credentials: run demo.sh env first"; return 1; }
  compose down --remove-orphans >/dev/null 2>&1 || true
  rm -rf -- "$ROOT/config" "$ROOT/data"
  mkdir -p "$ROOT/config" "$ROOT/data"
  chmod 0700 "$ROOT"
  # The credentials file is read-only inside (owned by this host user, uid 1000, the image's user too).
  docker run --rm -i --network none --read-only --user "$(id -u):$(id -g)" --tmpfs /tmp:size=16m \
    -v "$ROOT/data:/data" -v "$CREDENTIALS:/credentials:ro" \
    -e CLEARSTREAM_DATA_DIR=/data -e CLEARSTREAM_CONFIG_DIR=/tmp -e CLEARSTREAM_ADMIN_USERNAME=owner \
    "$img" python - < "$HERE/accounts.py" >&2 || { say "the demo account couldn't be made"; return 1; }
  compose up -d --no-build
  wait_healthy
  say "reset: the demo runs $img on a new database from $(date -u +%FT%TZ)"
}

cmd_up() {
  wait_docker
  guard_image "$(image)"
  guard_seed
  if [[ ! -s "$ROOT/data/clearstream.sqlite3" ]]; then
    say "no database yet: a reset makes one"
    cmd_reset
    return
  fi
  compose up -d --no-build
}

cmd_deploy() {
  local img=${1:?deploy IMAGE}
  guard_image "$img"
  sed -i "s|^DEMO_IMAGE=.*|DEMO_IMAGE=$img|" "$CONF/.env"
  cmd_reset
}

cmd_status() {
  echo "image $(image)"
  docker inspect -f 'app {{.Config.Image}} {{.State.Status}} health={{if .State.Health}}{{.State.Health.Status}}{{end}} since {{.State.StartedAt}}' "$CONTAINER" 2>/dev/null || echo "app: none"
  docker inspect -f 'door {{.State.Status}} health={{if .State.Health}}{{.State.Health.Status}}{{end}}' "$CONTAINER-door" 2>/dev/null || echo "door: none"
  sed -n 's/^DEMO_PORT=/port /p' "$CONF/.env" 2>/dev/null || true
  echo "public address: $(origin | grep . || echo none)"
  guard_seed && echo "seed $(du -sh "$SEED" | cut -f1) at $SEED"
  du -sh "$ROOT" 2>/dev/null || true
}

case "${1:-}" in
  install) cmd_install ;;
  env) shift; cmd_env "$@" ;;
  up) cmd_up ;;
  reset) cmd_reset ;;
  deploy) shift; cmd_deploy "$@" ;;
  down) compose down --remove-orphans ;;
  status) cmd_status ;;
  *) sed -n '2,16p' "$0" >&2; exit 2 ;;
esac
