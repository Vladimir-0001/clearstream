#!/usr/bin/env bash
# The 14-day leave-alone soak (docs/SOAK.md): a stranger's fresh install on a TEST host, then one probe a day.
# Run it ON the test host, once:
#
#   scripts/soak/soak-setup.sh [--dry-run] SOURCE [ROOT]
#
#   SOURCE  what a stranger clones: a git bundle of an OSS export (oss-export/README.md) or the public repo's URL.
#   ROOT    the soak's own folder (default /storage/clearstream-soak); it must not exist yet.
#
# What it does, as a stranger would, with one difference (its own Docker engine, below):
#   1. its own Docker engine: a docker:dind container (clearstream-soak-docker, hard caps SOAK_MEM 2560m and
#      2 CPUs, a quarter of the default CPU weight so CI and tests win when the host is busy, 4096 processes, restart
#      unless-stopped) whose socket is ROOT/run/docker.sock. The README's compose names its containers
#      clearstream-app and so on; in its own engine they never clash with the host's CI, release tests or other
#      installs, and nothing here touches the host's other containers;
#   2. `git clone SOURCE`, then the README's one command, `docker compose up -d --build`, with no .env and no VPN;
#   3. a film of the person's own: a 60 s test pattern in the downloads folder (made with the app image's ffmpeg);
#   4. the host helper and its watchdog from deployment/host-helper/install.sh, with helper.env naming that engine
#      (DOCKER_HOST) and nothing else: the VPN fixes stay off, as production has them;
#   5. a daily systemd user timer (clearstream-soak.timer, 09:00, Persistent) running ROOT/bin/soak-daily.sh, which
#      appends one JSON line a day to ROOT/results.jsonl.
# Refuses the owner's server (nas, or a host with the OSS export's private rules). Never copies a secret:
# no VPN credentials go in, so downloads stay off and the soak says so.
set -euo pipefail

DRY=0
[ "${1:-}" = --dry-run ] && { DRY=1; shift; }
SOURCE=${1:?usage: soak-setup.sh [--dry-run] SOURCE [ROOT]}
ROOT=${2:-/storage/clearstream-soak}
HERE=$(cd "$(dirname "$0")" && pwd)
DIND_IMAGE=${DIND_IMAGE:-docker:27.5.1-dind}
SOAK_MEM=${SOAK_MEM:-2560m}  # the Jetson has 7.4 GB and CI jobs take up to 4
HOST_DOCKER=unix:///var/run/docker.sock  # the host's own engine, whatever DOCKER_HOST the caller has
die() { echo "soak-setup: $*" >&2; exit 2; }

[[ $ROOT == /?*/?* && $ROOT != *..* && $ROOT != *[[:space:]]* ]] || die "ROOT must be an absolute path two levels deep"
case "$(hostname)" in nas*) die "never on the owner's server" ;; esac
[ ! -e "$HOME/.config/clearstream/oss-denylist.txt" ] || die "this host holds the OSS export's private rules: not a test host"
[ ! -e "$ROOT" ] || die "$ROOT exists: one soak per folder (read docs/SOAK.md to restart one)"
DOCKER_HOST=$HOST_DOCKER docker inspect clearstream-soak-docker >/dev/null 2>&1 && die "a clearstream-soak-docker container exists already"
systemctl --user cat clearstream-soak.timer >/dev/null 2>&1 && die "a clearstream-soak.timer exists already"
if [ -d "$HOME/.config/clearstream/host-helper" ]; then die "a host helper is installed for this user already"; fi
GID=$(getent group docker | cut -d: -f3) || die "no docker group"
if (( DRY )); then
  echo "would: run $DIND_IMAGE as clearstream-soak-docker ($SOAK_MEM), clone $SOURCE into $ROOT/tree, compose up," \
       "make the test film, install the host helper (DOCKER_HOST=unix://$ROOT/run/docker.sock), start clearstream-soak.timer"
  exit 0
fi

mkdir -p "$ROOT"/{docker,run,tree,bin,logs}
LOG=$ROOT/logs/setup.log
exec > >(tee -a "$LOG") 2>&1
echo "soak-setup: $(date -u +%FT%TZ) source=$(basename "$SOURCE") root=$ROOT"

# 1. its own engine. The tree is mounted at the same path inside, so compose's bind paths mean the same in both.
# The engine's iptables must match the host kernel's: a legacy-iptables host (the Jetson) makes dind's default
# nf_tables fail with "RULE_APPEND failed" and the engine never starts.
LEGACY=
iptables --version 2>/dev/null | grep -q legacy && LEGACY=1
DOCKER_HOST=$HOST_DOCKER docker run -d --name clearstream-soak-docker --privileged --restart unless-stopped \
  --memory "$SOAK_MEM" --memory-swap "$SOAK_MEM" --cpus 2 --cpu-shares 256 --pids-limit 4096 \
  -e DOCKER_TLS_CERTDIR= -e DOCKER_IPTABLES_LEGACY=$LEGACY \
  -v "$ROOT/docker:/var/lib/docker" -v "$ROOT/tree:$ROOT/tree" -v "$ROOT/run:/run/soak" \
  "$DIND_IMAGE" dockerd --host=unix:///run/soak/docker.sock --group="$GID" >/dev/null
export DOCKER_HOST=unix://$ROOT/run/docker.sock
for _ in $(seq 60); do docker version >/dev/null 2>&1 && break; sleep 2; done
docker version --format 'soak engine: {{.Server.Version}}' || die "the soak's engine never answered"

# 2. what a stranger does
git clone -q "$SOURCE" "$ROOT/tree/clearstream"
cd "$ROOT/tree/clearstream"
echo "soak-setup: cloned $(git log --oneline -1 | cut -c1-60)"
[ ! -e volumes/data/secrets/access/vpn/gluetun.env ] || die "the clone carries a VPN file: refusing"
docker compose up -d --build
echo "soak-setup: compose up done"

# 3. a film of the person's own (the app's own ffmpeg; the downloads folder is the README's default)
# Written as the folder's owner, as a person copying a film in would (the image's own user can't write there).
docker run --rm --user "$(stat -c %u:%g volumes/downloads)" --entrypoint ffmpeg -v "$PWD/volumes/downloads:/out" \
  clearstream-nas:local -v error -y \
  -f lavfi -i testsrc2=size=1280x720:rate=24 -f lavfi -i sine=frequency=440 -t 60 \
  -c:v libx264 -pix_fmt yuv420p -c:a aac /out/soak-own-film.mp4

# 4. the host helper, watchdog-only, pointed at the soak's engine (helper.env, which install.sh never writes)
mkdir -p "$HOME/.config/clearstream/host-helper"
printf 'DOCKER_HOST=unix://%s/run/docker.sock\n' "$ROOT" > "$HOME/.config/clearstream/host-helper/helper.env"
chmod 600 "$HOME/.config/clearstream/host-helper/helper.env"
deployment/host-helper/install.sh

# 5. the daily probe
cp "$HERE/soak-daily.sh" "$HERE/soak_probe.py" "$ROOT/bin/"
mkdir -p "$HOME/.config/systemd/user"
cat > "$HOME/.config/systemd/user/clearstream-soak.service" <<EOF
[Unit]
Description=Clearstream's leave-alone soak: one probe a day (docs/SOAK.md)

[Service]
Type=oneshot
Environment=SOAK_ROOT=$ROOT
ExecStart=/bin/bash $ROOT/bin/soak-daily.sh
TimeoutStartSec=1800
# The probe never takes a CI or test slot, and yields the host to them: low priority, idle I/O. (No CPUQuota: a
# user manager without the cpu controller delegated, as on the Jetson, ignores it; the probe's work runs inside the
# engine's own --cpus 2 cap.)
Nice=15
IOSchedulingClass=idle
EOF
cat > "$HOME/.config/systemd/user/clearstream-soak.timer" <<EOF
[Unit]
Description=Clearstream's leave-alone soak, daily at 09:00 host local time (docs/SOAK.md)

[Timer]
OnCalendar=*-*-* 09:00:00
Persistent=true

[Install]
WantedBy=timers.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now clearstream-soak.timer
python3 - "$ROOT" "$SOURCE" <<'PY'
import json, subprocess, sys, time
root, source = sys.argv[1], sys.argv[2]
sha = subprocess.run(["git", "-C", f"{root}/tree/clearstream", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
json.dump({"started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "epoch": int(time.time()), "sha": sha,
           "source": source.rsplit("/", 1)[-1], "days": 14, "vpn": "none: downloads off"}, open(f"{root}/started.json", "w"))
PY
echo "soak-setup: started; day 0 probe now, then daily at 09:00"
SOAK_ROOT=$ROOT bash "$ROOT/bin/soak-daily.sh"
tail -1 "$ROOT/results.jsonl"
