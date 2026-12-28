#!/usr/bin/env bash
# Deploy app from a reviewed Compose file without dropping Rackett connectivity.
set -euo pipefail

# Day 31 (docs/OPERATIONS.md "Updating safely"): a stranger's install updates with a health and smoke check and rolls
# back by itself: `app-update.sh check|update|undo|status [--yes]` (deployment/safe-update.py). The forms below stay
# the owner's production path (promote.sh) unchanged.
case "${1:-}" in
  check|update|undo|status) exec python3 "$(cd "$(dirname "$0")" && pwd)/safe-update.py" "$@" ;;
esac
check_only=false
owners_server=true
if [[ "${1:-}" == --check ]]; then
  check_only=true
  shift
elif [[ "${1:-}" == --check-install ]]; then
  # safe-update.py's pre-flight for everybody else's install: it has turned the owner's server away by then, and the
  # Rackett mapping below exists only there. A check only, always: no form that deploys can skip the mapping.
  check_only=true
  owners_server=false
  shift
fi
# Day 31 (docs/CONNECTORS.md "Installing on an existing server"): add Settings → Connectors' services to the install's
# Compose file, leaving gluetun untouched; refused while the running gluetun came from another file. Starts nothing.
if [[ "${1:-}" == --connectors ]]; then
  shift
  [[ $# == 2 ]] || { echo "Usage: $0 [--check] --connectors COMPOSE_FILE LIVE_PROJECT_DIRECTORY" >&2; exit 2; }
  flags=()
  if $check_only; then flags=(--check); fi
  exec python3 "$(cd "$(dirname "$0")" && pwd)/add-connectors.py" "${flags[@]}" "$1" "$2"
fi
if [[ $# != 2 ]]; then
  echo "Usage: $0 [--check] REVIEWED_COMPOSE_FILE LIVE_PROJECT_DIRECTORY" >&2
  exit 2
fi
compose_file=$1
project_dir=$2

# Consume the resolved config privately: it includes environment secrets, so do
# not echo it. Test the exact missing mapping that caused the Nov 4 regression.
docker compose --project-directory "$project_dir" -f "$compose_file" config --format json |
  OWNERS_SERVER=$owners_server python3 -c '
import json, os, sys
services = json.load(sys.stdin)["services"]
hosts = services["app"].get("extra_hosts", [])
if isinstance(hosts, dict):
    hosts = [f"{key}={value}" for key, value in hosts.items()]
expected = "nas.example.ts.net=host-gateway"
owners = os.environ["OWNERS_SERVER"] != "false"
if owners and (expected not in hosts or "rackett-tailnet" not in services):
    sys.exit("Refusing app update: Compose lacks the Rackett host mapping/forwarder. Use the reviewed merged configuration, not the stale project-root file.")
if owners:
    print("Rackett mapping and forwarder configuration verified")
devices = [d.get("source", "") if isinstance(d, dict) else str(d).split(":")[0]
           for d in services["app"].get("devices", [])]
nvidia = [d for d in devices if d.startswith("/dev/nvidia")]
if nvidia:
    # A device that does not exist stops the container from starting; refuse instead (docs/GPU-ENCODING.md).
    missing = [d for d in nvidia if not os.path.exists(d)]
    if missing:
        sys.exit(f"Refusing app update: GPU devices {missing} are missing (NVIDIA driver not loaded). "
                 "Fix the driver, or remove the GPU keys from the Compose file to run on the CPU.")
    print("NVIDIA devices present")
'
script_dir=$(cd "$(dirname "$0")" && pwd)
if grep -q '/usr/local/nvidia/lib' "$compose_file"; then
  nvidia_libs=${NVIDIA_LIBS:-$HOME/.config/clearstream/nvidia-libs}
  if [[ ! -d "$nvidia_libs" ]]; then  # a missing bind source would stop the container from starting
    echo "Refusing app update: run $script_dir/gpu/install-nvidia-libs.sh first ($nvidia_libs is missing)" >&2
    exit 1
  fi
  # Stale libraries only disable GPU encoding (the app falls back to the CPU), so this warns.
  "$script_dir/gpu/install-nvidia-libs.sh" --check "$nvidia_libs" ||
    echo "Warning: GPU encoding stays off until install-nvidia-libs.sh is run" >&2
fi

if $check_only; then
  exit 0
fi
# Server move (2026-12-25, docs/SERVER-MOVE.md): on the machine production left, a marker file says where it went and
# this form (the one that recreates production's app) refuses with its first line. The way back removes the marker.
moved=${STATIC_PRODUCTION_MOVED:-$HOME/.local/state/clearstream/production-moved}
if [[ -e "$moved" ]]; then
  echo "Refusing app update: $(head -n 1 "$moved" 2>/dev/null | cut -c1-200) (marker: $moved)" >&2
  exit 1
fi
# Day 27: the old container's log, saved just before it is recreated (recreating drops it). On day 26 a log saved by
# hand 14 minutes earlier lost the last 14.5 minutes. `--tail 3000`, never --since (docs/OPERATIONS.md "Day 25"); 0600,
# as it holds the family's requests. Not `before-*.log`: promote.sh saves that one, and speed-report.py reads it as a
# release's whole life. A failed save warns and the update goes on, as a rollback must.
container=${APP_CONTAINER:-clearstream-app}
logs=${DEPLOY_LOGS:-$HOME/.local/state/clearstream/deploy-logs}
if docker inspect "$container" >/dev/null 2>&1; then
  rev=$(docker inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$container" 2>/dev/null || true)
  [[ $rev =~ ^[0-9a-f]{7,40}$ ]] || rev=""  # no label: "<no value>"
  saved=$logs/recreate-${rev:0:7}${rev:+-}$(date -u +%Y%m%dT%H%M%SZ).log
  # A hung `docker logs` must not hold the update or a rollback either (review): 30 s, then KILL
  if (umask 077 && mkdir -p "$logs" && timeout -k 5 "${DEPLOY_LOGS_TIMEOUT:-30}" docker logs --tail 3000 "$container" > "$saved" 2>&1); then
    echo "Saved the old container's log: $saved ($(wc -l < "$saved") lines)"
  else
    rm -f "$saved"
    echo "Warning: could not save $container's log before recreating it" >&2
  fi
fi
docker compose --project-directory "$project_dir" -f "$compose_file" up -d --no-deps app
# Day 31 (OPERATIONS.md "What Clearstream looks after by itself"): old untagged Clearstream images go, keeping the newest
# two and every image a container uses; tagged ones (rollback tags) stay. A failure only warns: the update is done.
python3 "$script_dir/prune-images.py" || echo "Warning: old images weren't pruned (deployment/prune-images.py)" >&2
