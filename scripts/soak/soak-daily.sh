#!/usr/bin/env bash
# The leave-alone soak's daily run (docs/SOAK.md), from clearstream-soak.timer: the probe inside the app
# (soak_probe.py), then what the host saw. Appends ONE JSON line to $SOAK_ROOT/results.jsonl and never acts on the
# install: it reads only (the probe's sign-in, search, Get & play press and play are what a person would do).
set -uo pipefail

ROOT=${SOAK_ROOT:?SOAK_ROOT}
export DOCKER_HOST=unix://$ROOT/run/docker.sock
BIN=$(cd "$(dirname "$0")" && pwd)
TMP=$(mktemp -d)
trap 'rm -r "$TMP"' EXIT

HOST_DOCKER=unix:///var/run/docker.sock  # the host's own engine
# The probe's own timeout runs inside the container, so a hung probe is killed there and can't overlap the next
# day's run; the outer one only stops a hung docker client.
timeout 960 docker exec -i clearstream-app timeout 900 python - < "$BIN/soak_probe.py" > "$TMP/probe.json" \
  2> "$TMP/probe.err"
echo "probe rc=$?" > "$TMP/probe.rc"
docker ps -a --format '{{.Names}}' > "$TMP/names" 2>/dev/null
# shellcheck disable=SC2046
docker inspect --format '{{.Name}}|{{.State.Status}}|{{.RestartCount}}|{{.State.StartedAt}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}' \
  $(cat "$TMP/names") > "$TMP/containers" 2>/dev/null
DOCKER_HOST=$HOST_DOCKER docker inspect --format '{{.State.Status}}|{{.RestartCount}}|{{.State.StartedAt}}' clearstream-soak-docker \
  > "$TMP/engine" 2>/dev/null
DOCKER_HOST=$HOST_DOCKER docker system df --format '{{.Type}}|{{.Size}}|{{.Reclaimable}}' > "$TMP/hostdf" 2>/dev/null
docker system df --format '{{.Type}}|{{.Size}}|{{.Reclaimable}}' > "$TMP/dockerdf" 2>/dev/null
systemctl --user is-active clearstream-watchdog.timer clearstream-helper > "$TMP/units" 2>/dev/null

python3 - "$ROOT" "$TMP" <<'PY' >> "$ROOT/results.jsonl"
import json, os, shutil, sys, time
from pathlib import Path

root, tmp = Path(sys.argv[1]), Path(sys.argv[2])
now = time.time()
started = json.loads((root / "started.json").read_text()) if (root / "started.json").exists() else {}
line = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "day": int((now - started["epoch"]) // 86400) if started else None, "sha": started.get("sha")}
try:
    line["probe"] = json.loads((tmp / "probe.json").read_text().strip().splitlines()[-1])
except (ValueError, IndexError):
    line["probe"] = {"ok": False, "why": ((tmp / "probe.rc").read_text().strip() + ": "
                                          + (tmp / "probe.err").read_text()[-300:]).strip()}
steps = ("sign_in", "search", "get_and_play", "own_film", "health")
line["worked"] = [s for s in steps if line["probe"].get(s, {}).get("ok")]
line["failed"] = [s for s in steps if not line["probe"].get(s, {}).get("ok")]
line["containers"] = {}
for row in (tmp / "containers").read_text().splitlines():
    name, status, restarts, since, health = (row.split("|") + [""] * 5)[:5]
    line["containers"][name.lstrip("/")] = {"status": status, "restarts": int(restarts or 0), "since": since,
                                            "health": health or None}
engine = (tmp / "engine").read_text().strip().split("|")
line["engine"] = {"status": engine[0], "restarts": int(engine[1]), "since": engine[2]} if len(engine) == 3 else None
line["disk_free_gb"] = round(shutil.disk_usage(root).free / 1024**3, 1)
line["root_free_gb"] = round(shutil.disk_usage("/").free / 1024**3, 1)
line["docker_df"] = (tmp / "dockerdf").read_text().strip().splitlines()  # the soak's engine
line["host_docker_df"] = (tmp / "hostdf").read_text().strip().splitlines()  # the Jetson's own Docker (CI)
line["units"] = (tmp / "units").read_text().split()
events = Path(os.path.expanduser("~/.local/state/clearstream/host-helper/events.jsonl"))
acts: dict[str, int] = {}
if events.exists():
    for raw in events.read_text().splitlines():
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if e.get("by") == "watchdog" and now - float(e.get("at", 0)) < 86400:
            key = f"{e.get('action')}:{'ok' if e.get('ok') else 'failed'}"
            acts[key] = acts.get(key, 0) + 1
line["watchdog_actions_24h"] = acts
# Downloads on or off today (the probe's Get & play answer): VPN credentials can be added mid-soak (docs/SOAK.md)
# without restarting the clock, and every day says which side it was on.
line["downloads"] = line["probe"].get("get_and_play", {}).get("downloads", "unknown")
line["vpn_added"] = started.get("vpn_added")
# Outside access: a tunnel is a connector container in the soak's engine; with none, the class is unmeasured.
tunnels = {n: c for n, c in line["containers"].items() if "cloudflared" in n or "tailscale" in n}
line["tunnel"] = tunnels or "none: no Cloudflare or tailnet connector on this install (unmeasured)"
# The helper must watch the soak's engine, not the host's Docker.
env = Path(os.path.expanduser("~/.config/clearstream/host-helper/helper.env"))
line["helper_watches_soak_engine"] = env.exists() and f"DOCKER_HOST=unix://{root}/run/docker.sock" in env.read_text()
print(json.dumps(line, sort_keys=True))
PY
