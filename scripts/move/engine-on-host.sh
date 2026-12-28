#!/bin/bash
# engine-on-host.sh run|recover|status|find RUN_DIR -- the half of an ENGINE release that runs on the production box
# (docs/OPENING-ENGINE.md "Releasing a new engine"). engine-release.sh copies it and a params file into RUN_DIR on the
# box and starts it detached (setsid), so a dropped SSH link can't stop it halfway. The app's release-on-host.sh
# releases only the app; this one recreates only the engine's container, never gluetun, qBittorrent or the app.
#
# The candidate is TAG (clearstream-engine:<12 hex>, scripts/ci/build-engine-image.sh) whose fingerprint (layers and
# run config, the same format as release-on-host.sh) is FP. The compose file names the engine's image by such a tag,
# so a release edits that one line (no moving "live" tag: the line says which engine runs).
# find: print TAG's image id here if its fingerprint is FP, "other" if TAG names a different image, nothing if absent.
# run: refuse unless exactly one compose line names a clearstream-engine image, the engine service runs that image,
#   and TAG is here -> count what the old engine holds (inside the container, numbers only) -> tag the old image
#   before-NEW12-TS -> edit that one line -> recreate only ENGINE_SERVICE (--no-deps) -> running TAG, the API
#   answering, compose healthy -> every state key restored by the restart, no refused resume data, the VPN up, no
#   torrent parked that wasn't, the other containers untouched -> watch ENGINE_WATCH_MIN minutes. Any failure: the line
#   goes back, the old engine is recreated and checked, and the run ends "rolled-back" (exit 9).
# recover: for a run that died itself: if it got as far as editing the line, put the old image back the same way.
# status: the run's phase and its last lines.
#
# Phases: start -> checked -> editing -> edited -> up -> ready -> verified -> watching -> released | rolled-back |
# rollback-failed | refused | abandoned. "editing" to "watching" (MIDWAY) can leave the box on the new engine; a
# TERM/INT/HUP there rolls back, and recover covers a kill -9 or a reboot.
# Nothing here prints a title, a token or a compose file's text: the probe counts, and logs are matched, not shown.
set -u
umask 077
cmd=${1:-}; RUN=${2:-}
[[ -n "$RUN" && -f "$RUN/params" ]] || { echo "usage: $0 run|recover|status|find RUN_DIR (with RUN_DIR/params)" >&2
  exit 2; }
# shellcheck source=/dev/null
. "$RUN/params"
: "${FP:?}" "${TAG:?}" "${PROJECT_DIR:?}" "${COMPOSE_FILES:?}"
SERVICE=${ENGINE_SERVICE:-opening-engine}; CONTAINER=${ENGINE_CONTAINER:-clearstream-engine}
READY_SECS=${ENGINE_READY_SECS:-120}; SETTLE_SECS=${ENGINE_SETTLE_SECS:-90}; RECHECK_SECS=${ENGINE_RECHECK_SECS:-600}
WATCH_MIN=${ENGINE_WATCH_MIN:-3}; WATCH_EVERY=${ENGINE_WATCH_EVERY:-60}; UP_SECS=${ENGINE_UP_SECS:-300}
MIN_FREE_GIB=${MIN_FREE_GIB:-2}; PY=${PY:-python3}
MIDWAY=" editing edited up ready verified watching "
NEW12=${TAG##*:}
STATE=$(dirname "$RUN")
# The engine's image line; a trailing YAML comment (whitespace, then #) is allowed and kept as it is: a release swaps
# only the ref, so production's own note on that line survives every release and rollback.
LINE_RE='^[[:space:]]*image:[[:space:]]*["'"'"']?clearstream-engine:[^[:space:]"'"'"']+["'"'"']?([[:space:]]+#.*)?[[:space:]]*$'
# (a restart's "resume data refused" follows the logger name; an adopt's "fresh resume data refused" is not a restart's)
BAD_RE=' restart: [0-9a-f]{8} not restored \(|[0-9] [a-z_.]+ resume data refused: | restart: [0-9a-f]{8} waits: libtorrent refuses|Traceback'

say() { echo "[$(date -u +%TZ)] $*"; }
phase() {
  { echo "$1" > "$RUN/phase.tmp" && mv -f "$RUN/phase.tmp" "$RUN/phase"; } || say "WARNING: could not write phase $1"
  say "phase: $1"
}
finish() { phase "$1"; echo "$2" > "$RUN/result"; say "RESULT: $2"; rm -f "$RUN/pid"; exit "$3"; }
compose() {  # TIMEOUT (seconds) bounds it when set
  local f args=(--project-directory "$PROJECT_DIR")
  IFS=: read -ra fs <<< "$COMPOSE_FILES"; for f in "${fs[@]}"; do args+=(-f "$f"); done
  ${TIMEOUT:+timeout "$TIMEOUT"} docker compose "${args[@]}" "$@"
}
# The same format as release-on-host.sh and engine-release.sh (the PC computes FP the same way)
fingerprint() {
  docker image inspect -f '{{json .RootFS.Layers}}{{json .Config.Env}}{{json .Config.Entrypoint}}{{json .Config.Cmd}}
{{- json .Config.Labels}}{{json .Config.Healthcheck}}{{json .Config.User}}{{json .Config.WorkingDir}}
{{- json .Config.ExposedPorts}}{{json .Config.Volumes}}' "$1" 2>/dev/null | sha256sum | cut -d' ' -f1
}
candidate() {  # TAG's id when its fingerprint is FP; "other" when TAG names something else
  local id; id=$(docker image inspect -f '{{.Id}}' "$TAG" 2>/dev/null) || return 1
  [[ "$(fingerprint "$id")" == "$FP" ]] && { echo "$id"; return 0; }
  echo other; return 1
}
live() { docker inspect -f '{{.Image}}' "$CONTAINER" 2>/dev/null; }
up() {  # only the engine; its exit code is compose's, not tail's
  TIMEOUT=$UP_SECS compose up -d --no-deps --no-build --pull never "$SERVICE" 2>&1 | tail -2
  return "${PIPESTATUS[0]}"
}
# The engine service's image and container name as compose resolves them (all files merged), "IMAGE NAME"
svc() {
  compose config --format json 2>/dev/null | "$PY" -c 'import json, sys
s = (json.load(sys.stdin).get("services") or {}).get(sys.argv[1]) or {}
print(s.get("image") or "-", s.get("container_name") or "-")' "$SERVICE"
}
# Inside the engine's container, as its own user: numbers only, never a name, a path or the token. keys = the state
# folder's torrents (adopt.keys), torrents/parked/vpn from /api/v2/clearstream/health, done = each torrent's verified
# bytes (size - amount_left; kept in RUN, only sums are logged), checking = torrents still re-verifying, chk = their
# hash prefixes (a re-verifying torrent's done climbs back from what its check has read so far).
probe() {
  timeout 30 docker exec -i "$CONTAINER" python - <<'PY'
import http.client, json, os, socket
from pathlib import Path

class Conn(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=10)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(10)
        self.sock.connect(self.path)

token = Path(os.environ["CLEARSTREAM_ENGINE_TOKEN_FILE"]).read_text().strip()
sock = os.environ.get("CLEARSTREAM_ENGINE_API_SOCKET", "/run/engine/api.sock")

def get(path):
    c = Conn(sock)
    c.request("GET", path, headers={"X-Engine-Token": token})
    r = c.getresponse()
    body = r.read()
    if r.status != 200:
        raise SystemExit(f"{path}: HTTP {r.status}")
    return json.loads(body)

state = Path(os.environ.get("CLEARSTREAM_ENGINE_STATE", "/state"))
keys = set()
for sub, ext in (("torrents", ".torrent"), ("resume", ".resume"), ("meta", ".json")):
    for p in (state / sub).glob(f"*{ext}"):
        stem = p.name[: -len(ext)]
        if len(stem) == 40 and all(c in "0123456789abcdef" for c in stem):
            keys.add(stem)
h = get("/api/v2/clearstream/health")
rows = get("/api/v2/torrents/info")
parked = h.get("parked", 0)
done = {r["hash"][:12]: max(0, int(r.get("size") or 0) - int(r.get("amount_left") or 0)) for r in rows}
chk = sorted(r["hash"][:12] for r in rows if "checking" in str(r.get("state", "")).lower())
print(json.dumps({"keys": len(keys), "torrents": h.get("torrents"), "rows": len(rows),
                  "parked": parked if isinstance(parked, int) else len(parked), "vpn": h.get("vpn"),
                  "checking": len(chk), "chk": chk,
                  "busy": sum(1 for r in rows if float(r.get("progress") or 0) < 1), "done": done}))
PY
}
field() { "$PY" -c 'import json, sys; print(json.load(open(sys.argv[1])).get(sys.argv[2]))' "$1" "$2"; }
# FILE KEY: the field as a whole number, or nothing and a failure. Every (( )) takes its counts from here: under set -u
# a "None" in (( )) would end the runner midway instead of rolling back.
num() {
  "$PY" -c 'import json, sys
v = json.load(open(sys.argv[1])).get(sys.argv[2])
if type(v) is not int:
    sys.exit(1)
print(v)' "$1" "$2" 2>/dev/null
}
summary() {  # a probe file's counts, without the per-torrent bytes
  "$PY" -c 'import json, sys
p = json.load(open(sys.argv[1]))
print("keys=%s torrents=%s parked=%s vpn=%s busy=%s checking=%s verified=%.1f MB" % (p["keys"], p["torrents"],
      p["parked"], p["vpn"], p["busy"], p["checking"], sum(p["done"].values()) / 1e6))' "$1"
}
# lost: verified bytes the restart lost (per torrent, before - after when positive), what was gained, in MB, and the
# torrents still re-verifying after it with their bytes from before (MB). Those are left out of lost and gained: their
# done is only what the check has read so far, and it comes back as the check reads on (the final count waits for it).
lost() {
  "$PY" -c 'import json, sys
pa, pb = (json.load(open(f)) for f in sys.argv[1:3])
a, b, chk = pa["done"], pb["done"], set(pb.get("chk") or ())
lost = sum(max(0, v - b.get(k, 0)) for k, v in a.items() if k in b and k not in chk)
gone = sum(1 for k in a if k not in b)
gain = sum(max(0, b[k] - a.get(k, 0)) for k in b if k not in chk)
print("%.1f %d %.1f %d %.1f" % (lost / 1e6, gone, gain / 1e6, len(chk), sum(a.get(k, 0) for k in chk) / 1e6))' "$1" "$2"
}
said_lost() {  # LABEL: the lost line from the last lost(), with the torrents still re-verifying
  local s="$1: ${lmb} MB; torrents gone: $gone; downloaded meanwhile: ${gmb} MB"
  (( nchk == 0 )) || s+="; still re-verifying: $nchk ($chkmb MB before the stop, not counted yet)"
  say "$s"
}
siblings() {  # every other running container of the compose project: "name started-at"
  local id
  for id in $(compose ps -q 2>/dev/null); do
    docker inspect -f '{{.Name}} {{.State.StartedAt}}' "$id" 2>/dev/null
  done | grep -v "^/$CONTAINER " | sort
}
# The one compose line naming the engine's image: FILE:LINENO:REF (fails unless exactly one, in all files)
image_line() {
  local f n hits=() ref
  IFS=: read -ra fs <<< "$COMPOSE_FILES"
  for f in "${fs[@]}"; do
    while IFS=: read -r n _; do hits+=("$f:$n"); done < <(grep -nE "$LINE_RE" "$f" 2>/dev/null)
  done
  (( ${#hits[@]} == 1 )) || { echo "${#hits[@]}"; return 1; }
  f=${hits[0]%:*}; n=${hits[0]##*:}
  ref=$(ref_at "$f" "$n")
  echo "$f:$n:$ref"
}
ref_at() {  # FILE LINENO: the image ref on that line, its trailing comment left out (it may name another tag)
  sed -n "${2}p" "$1" | sed -E 's/[[:space:]]+#.*$//' | grep -oE 'clearstream-engine:[^[:space:]"'"'"']+'
}
set_ref() {  # FILE LINENO REF: that line names REF, nothing else changes; written in place (owner, mode, inode kept)
  local f=$1 n=$2 ref=$3
  sed "${n}s|clearstream-engine:[^[:space:]\"']*|$ref|" "$f" > "$RUN/compose.new" || return 1
  [[ "$(diff "$f" "$RUN/compose.new" | grep -c '^[<>]')" -le 2 ]] &&
    [[ "$(ref_at "$RUN/compose.new" "$n")" == "$ref" ]] ||
    { rm -f "$RUN/compose.new"; return 1; }
  cat "$RUN/compose.new" > "$f"; local rc=$?; rm -f "$RUN/compose.new"; return $rc
}
# Ready = running WANT, the API answering the probe, compose's health check healthy (or none), within READY_SECS.
# Writes RUN/$2 (the first answering probe) and says when the API first answered, counted from T0.
ready() {
  local want=$1 out=$2 end=$((SECONDS + READY_SECS)) st h img api=0
  while (( SECONDS < end )); do
    read -r st h img <<< "$(docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}} {{.Image}}' "$CONTAINER" 2>/dev/null)"
    [[ "$h" == unhealthy || "$st" == exited || "$st" == dead ]] && { say "not ready: $st, health=$h"; return 1; }
    if [[ "$st" == running && "$img" == "$want" ]] && (( api == 0 )) && probe > "$RUN/$out" 2>/dev/null; then
      api=1; say "API answering $(( $(date +%s) - T0S )) s after the recreate began"
    fi
    if (( api )) && [[ "$h" == healthy || "$h" == none ]]; then
      say "health=$h $(( $(date +%s) - T0S )) s after the recreate began"; return 0
    fi
    sleep 1
  done
  say "not ready after ${READY_SECS}s (status=${st:-?} health=${h:-?} api=$api)"; return 1
}
newlogs() { docker logs --since "$T0" "$CONTAINER" 2>&1; }

rollback() {  # the line back to the old image, recreate, check; never returns
  trap '' TERM INT HUP
  say "ROLLBACK: $1"
  echo "$1" > "$RUN/rollback-reason"
  local f n ref
  IFS=: read -r f n ref < "$RUN/line"
  set_ref "$f" "$n" "$ref" || cat "$RUN/compose.bak" > "$f" ||
    finish rollback-failed "rollback-failed: could not put $ref back in the compose file ($1)" 8
  T0=$(date -u +%Y-%m-%dT%H:%M:%SZ); T0S=$(date +%s)
  up || say "compose up rc=$? during the rollback; checking the container anyway"
  if ready "$OLD" probe.rollback && [[ "$(live)" == "$OLD" ]]; then
    say "rollback: $(summary "$RUN/probe.rollback")"
    finish rolled-back "rolled-back: $1; the engine runs the old image again ($ref)" 9
  fi
  finish rollback-failed "rollback-failed: the old engine is not ready after the rollback ($1); live=$(live)" 8
}

case $cmd in
status)
  echo "phase=$(cat "$RUN/phase" 2>/dev/null || echo none) pid=$(cat "$RUN/pid" 2>/dev/null || echo -)"
  [[ -f "$RUN/result" ]] && echo "result=$(cat "$RUN/result")"
  tail -n 5 "$RUN/log" 2>/dev/null; exit 0;;
recover)
  ph=$(cat "$RUN/phase" 2>/dev/null || echo none)
  case $ph in released|rolled-back|rollback-failed|refused|abandoned)
    echo "recover: nothing to do, the run ended $ph"; exit 0;; esac
  echo $$ > "$RUN/recover-pid"
  exec 9>>"$STATE/lock"
  flock -w 30 9 || { echo "recover: refused: a run still holds $STATE/lock (alive)" >&2; exit 1; }
  echo $$ > "$RUN/pid"
  ph=$(cat "$RUN/phase" 2>/dev/null || echo none)
  if [[ "$MIDWAY" == *" $ph "* ]]; then
    OLD=$(cat "$RUN/old-image"); rollback "recover: the run died at phase $ph"
  fi
  finish abandoned "abandoned at phase $ph: the compose file was never edited and nothing was recreated" 1;;
find) candidate; exit 0;;
run) ;;
*) echo "usage: $0 run|recover|status|find RUN_DIR" >&2; exit 2;;
esac

# ---- run
exec 9>>"$STATE/lock"
flock -n 9 || { echo "another engine release holds $STATE/lock" > "$RUN/result"; echo refused > "$RUN/phase"; exit 1; }
echo $$ > "$RUN/pid"
phase start
for d in "$STATE"/*/; do  # an earlier run that stopped between images must be recovered first
  d=${d%/}; [[ "$d" == "$RUN" || ! -f "$d/phase" ]] && continue
  [[ "$MIDWAY" == *" $(cat "$d/phase") "* ]] &&
    finish refused "refused: $(basename "$d") died at phase $(cat "$d/phase"); run engine-release.sh --recover first" 1
done

[[ "$TAG" =~ ^clearstream-engine:[0-9a-f]{12}$ ]] || finish refused "refused: $TAG is not clearstream-engine:<12 hex>" 1
IMAGE=$(candidate) || finish refused "refused: $TAG is not here with fingerprint ${FP:0:12} ($IMAGE)" 1
OLD=$(live)
[[ "$OLD" =~ ^sha256:[0-9a-f]{64}$ ]] || finish refused "refused: no running $CONTAINER" 1
[[ "$OLD" != "$IMAGE" ]] || finish refused "refused: $TAG is already the running engine" 1
compose config -q || finish refused "refused: compose config does not parse" 1
LINE=$(image_line) || finish refused "refused: $LINE compose lines name a clearstream-engine image, need exactly 1" 1
IFS=: read -r FILE LNO OLDREF <<< "$LINE"
read -r SVCIMG SVCNAME <<< "$(svc)"
[[ "$SVCIMG" == "$OLDREF" ]] || finish refused "refused: service $SERVICE resolves to $SVCIMG, the line names $OLDREF" 1
[[ "$SVCNAME" == "$CONTAINER" ]] || finish refused "refused: service $SERVICE runs as container $SVCNAME, not $CONTAINER" 1
[[ "$(docker image inspect -f '{{.Id}}' "$OLDREF" 2>/dev/null)" == "$OLD" ]] ||
  finish refused "refused: $OLDREF does not name the running engine's image; fix that by hand first" 1
[[ -w "$FILE" ]] || finish refused "refused: cannot write the compose file that names $OLDREF" 1
{ echo "$OLD" > "$RUN/old-image" && echo "$LINE" > "$RUN/line" && cp -p "$FILE" "$RUN/compose.bak"; } ||
  finish refused "refused: cannot write $RUN" 1
DROOT=$(docker info -f '{{.DockerRootDir}}' 2>/dev/null)
for d in "${DROOT:-/nonexistent}" "$STATE" "$(dirname "$FILE")"; do
  g=$(df -P -BG "$d" 2>/dev/null | awk 'NR == 2 { print $4 }' | tr -dc 0-9)
  [[ -n "$g" ]] && (( g >= MIN_FREE_GIB )) || finish refused "refused: ${g:-?} GiB free at $d, need $MIN_FREE_GIB" 1
done
probe > "$RUN/probe.pre" 2>"$RUN/probe.err" || finish refused "refused: the old engine's API did not answer the count \
($(tail -c 120 "$RUN/probe.err"))" 1
siblings > "$RUN/siblings.pre"
say "live $OLDREF ($OLD) health=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' \
"$CONTAINER") restarts=$(docker inspect -f '{{.RestartCount}}' "$CONTAINER") -> $TAG ($IMAGE)"
say "before: $(summary "$RUN/probe.pre"); other containers: $(wc -l < "$RUN/siblings.pre")"
phase checked

TS=$(date -u +%Y%m%d%H%M%S)
BT=clearstream-engine:before-$NEW12-$TS
docker tag "$OLD" "$BT" || finish refused "refused: docker tag $BT failed" 1
echo "$BT" > "$RUN/before-tag"
trap 'rollback "stopped by a signal"' TERM INT HUP
phase editing  # before the line changes: a death from here on is midway, and recover puts the old image back
set_ref "$FILE" "$LNO" "$TAG" || rollback "could not edit the compose line"
read -r SVCIMG _ <<< "$(svc)"
[[ "$SVCIMG" == "$TAG" ]] || rollback "after the edit, service $SERVICE resolves to $SVCIMG, not $TAG"
phase edited
probe > "$RUN/probe.pre" 2>/dev/null || say "the last count before the stop failed; using the earlier one"
T0=$(date -u +%Y-%m-%dT%H:%M:%SZ); T0S=$(date +%s)
up || rollback "compose up failed (rc $?)"
say "recreated in $(( $(date +%s) - T0S )) s (the old engine's stop writes every torrent's resume data first)"
phase up
ready "$IMAGE" probe.post || rollback "the new engine was not ready within ${READY_SECS}s"
phase ready

# The restart, judged from the new engine's own log lines and counts
newlogs > "$RUN/new.log.tmp"
nbad=$(grep -cE "$BAD_RE" "$RUN/new.log.tmp")
nwarm=$(grep -cE ' restart: [0-9a-f]{8} warm removed' "$RUN/new.log.tmp")
# libtorrent rehashes a torrent from zero when it rejects its resume file (a wanted file missing or shorter than the
# resume says); the engine logs that as "libtorrent <key8>: fastresume_rejected_alert error=...". A note, not a failure:
# the torrent re-verifies what is on disk.
rej=$(grep -oE ' libtorrent [0-9a-f]{8}: fastresume_rejected_alert( error="[^"]*")?' "$RUN/new.log.tmp" |
  sed -E 's/^ libtorrent ([0-9a-f]{8}): fastresume_rejected_alert/\1/' | sort -u | tr '\n' ';')
acts=$(grep -oE ' restart: [0-9a-f]{8} (resume|recheck|forget|drop|finish_handover|wait) \(' "$RUN/new.log.tmp" |
  awk '{ n[$3]++; t++ } END { for (a in n) printf "%s=%d ", a, n[a]; printf "total=%d", t + 0 }')
api=$(grep -cE ' API on ' "$RUN/new.log.tmp"); ton=$(grep -cE ' torrents on ' "$RUN/new.log.tmp")
rm -f "$RUN/new.log.tmp"
say "restart lines: $acts warm_removed=$nwarm refused_or_failed=$nbad; API line=$api torrents line=$ton"
[[ -z "$rej" ]] || say "NOTE: libtorrent rejected resume data, rehashing from zero: ${rej%;}"
(( nbad == 0 )) || rollback "the new engine refused or failed to restore $nbad torrent(s)"
(( api >= 1 && ton >= 1 )) || rollback "the new engine never logged its API and torrent lines"
# Settle: a recheck re-verifies before its bytes count again; wait for none checking (up to SETTLE_SECS)
end=$((SECONDS + SETTLE_SECS))
while probe > "$RUN/probe.tmp" 2>/dev/null && c=$(num "$RUN/probe.tmp" checking) && (( c > 0 )) && (( SECONDS < end )); do
  sleep 3
done
[[ -s "$RUN/probe.tmp" ]] && mv -f "$RUN/probe.tmp" "$RUN/probe.post"
read -r lmb gone gmb nchk chkmb <<< "$(lost "$RUN/probe.pre" "$RUN/probe.post")"
say "after: $(summary "$RUN/probe.post")"
said_lost "verified bytes lost by the restart"
total=${acts##*total=}
keys=$(num "$RUN/probe.pre" keys) || keys=0
(( total + nwarm >= keys )) ||
  say "NOTE: $((total + nwarm)) restart decisions for $keys state keys counted before the stop"
[[ "$(field "$RUN/probe.post" vpn)" == up ]] || rollback "the new engine reports the VPN $(field "$RUN/probe.post" vpn)"
pa=$(num "$RUN/probe.pre" parked) && pb=$(num "$RUN/probe.post" parked) ||
  rollback "no parked count to compare: $(field "$RUN/probe.pre" parked) before, $(field "$RUN/probe.post" parked) after"
(( pb <= pa )) || rollback "torrents parked: $pa before, $pb after"
# A restart drops warm-ups and forgets/drops finished or orphaned entries by design; anything else gone is a loss
dropped=$(( nwarm + $(grep -oE '(forget|drop)=[0-9]+' <<< "$acts" | awk -F= '{ t += $2 } END { print t + 0 }') ))
(( gone <= dropped )) ||
  rollback "$gone torrent(s) the old engine listed are gone after the restart, $dropped by design"
siblings > "$RUN/siblings.post"
cmp -s "$RUN/siblings.pre" "$RUN/siblings.post" ||
  rollback "another container of the project restarted ($(comm -13 "$RUN/siblings.pre" "$RUN/siblings.post" | cut -d' ' -f1 | tr '\n' ' '))"
phase verified

phase watching
for ((m = 1; m <= WATCH_MIN; m++)); do
  sleep "$WATCH_EVERY" 9>&- & wait $!
  [[ "$(docker inspect -f '{{.Image}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}} {{.RestartCount}}' \
    "$CONTAINER" 2>/dev/null)" =~ ^"$IMAGE "(healthy|none)" 0"$ ]] || rollback "container not healthy, restarted or image changed at watch $m"
  probe > "$RUN/probe.watch" 2>/dev/null || rollback "the API stopped answering at watch $m"
  nbad=$(newlogs | grep -cE "$BAD_RE")
  say "watch $m/$WATCH_MIN: $(summary "$RUN/probe.watch") refused_or_failed=$nbad"
  [[ "$(field "$RUN/probe.watch" vpn)" == up ]] || rollback "VPN $(field "$RUN/probe.watch" vpn) at watch $m"
  (( nbad == 0 )) || rollback "$nbad failure line(s) at watch $m"
  siblings > "$RUN/siblings.post"; cmp -s "$RUN/siblings.pre" "$RUN/siblings.post" ||
    rollback "another container of the project restarted at watch $m"
done
# Rechecks: a torrent still re-verifying counts its bytes only once its check is done. Wait for none checking (up to
# RECHECK_SECS more), then count again. Lost bytes are reported, never a rollback, so a count that fails here ends the
# wait with a note; the watch above already judged the engine.
last="$RUN/probe.post"; [[ -s "$RUN/probe.watch" ]] && last="$RUN/probe.watch"
if (( nchk > 0 )) || { c=$(num "$last" checking) && (( c > 0 )); }; then
  cp -f "$last" "$RUN/probe.final"
  end=$((SECONDS + RECHECK_SECS))
  while c=$(num "$RUN/probe.final" checking) && (( c > 0 )) && (( SECONDS < end )); do
    sleep 3 9>&- & wait $!
    probe > "$RUN/probe.tmp" 2>/dev/null && mv -f "$RUN/probe.tmp" "$RUN/probe.final" ||
      { say "NOTE: a count failed while waiting for the rechecks"; break; }
  done
  read -r lmb gone gmb nchk chkmb <<< "$(lost "$RUN/probe.pre" "$RUN/probe.final")"
  say "after the rechecks: $(summary "$RUN/probe.final")"
  said_lost "verified bytes lost by the restart, rechecks done"
  (( nchk == 0 )) || say "NOTE: $nchk torrent(s) still re-verifying after ${RECHECK_SECS}s more; their bytes are not counted"
fi
trap - TERM INT HUP
finish released "released $TAG ($IMAGE); rollback image $OLDREF (also tagged $BT); compose backup $RUN/compose.bak" 0
