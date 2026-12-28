#!/bin/bash
# remote-release.sh -- release one gated image to the production box over SSH (Q9 in docs/SERVER-MOVE.md).
#
#   remote-release.sh SHA7 [--soak 1h ...]        an image beta's ledger passed (scripts/beta/ledger.py check SHA7 ARGS)
#   remote-release.sh --image sha256:ID --receipt TEXT
#                                                 an image a gate passed outside the ledger (the desk's batch gate);
#                                                 TEXT names that gate run and goes into the run's record
#   remote-release.sh --status | --recover        the box's latest run; recover one that died between images
#   remote-release.sh --rollback                  put the newest released run's old image back by hand (exit 9 when done)
#
# Every rollback, automatic or --rollback, turns auto_dedupe off before the old image starts and puts the remembered
# value back on the next release whose app has the kept-copies guard (lead 2026-12-26; Q9 in docs/SERVER-MOVE.md).
#
# From this PC: check the gate's image by id, copy release-on-host.sh, postdeploy-check.py and a params file into a new
# run folder on the box, ship the image (docker save | ssh BOX docker load) unless the box already has it, start the
# runner there with setsid and follow its log. The box knows the image by its revision label and a fingerprint of its
# layers and run config, never by id: the classic and containerd image stores give one image different ids. The
# runner does the backup, tags, recreate, checks, watch and rollback against the box's own Docker; a dropped link
# only stops the following, and this script keeps reconnecting (FOLLOW_GIVEUP seconds without a link, FOLLOW_DEADLINE
# in all). The run ends released (exit 0), rolled-back (9), rollback-failed (8), or refused/abandoned (1: the live
# image was never moved); 4 = lost contact or no end by the deadline, the run goes on: ask --status later;
# 5 = the runner died: run --recover.
#
# Where the box is, its project folder and compose files come from a private env file, never from Git:
# RELEASE_ENV (default ~/.local/state/clearstream/private/release-new.env, mode 600), with
#   NEW_SSH=user@host  SSH_OPTS="-p 22"  PROJECT_DIR=/path  COMPOSE_FILES=/path/a.yml[:/path/b.yml]
#   SERVICE=app  CONTAINER=clearstream-app  LIVE_TAG=clearstream-nas:<the tag the compose file runs>
#   POSTDEPLOY_ARGS="--url https://<the box's address>"   optional: STATE_DIR (on the box, default
#   .local/state/static-release under the SSH user's home), DB_IN_CONTAINER, BACKUP_DIR_IN_CONTAINER, HEALTHZ,
#   READY_SECS, WATCH_MIN (10), WATCH_EVERY (60), MIN_FREE_GIB (2), MIN_UPTIME (120), UP_SECS (300),
#   PY (python3 on the box), PHONE (yes)
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
ENVF=${RELEASE_ENV:-$HOME/.local/state/clearstream/private/release-new.env}
NODE=${NODE:-$HOME/.local/bin/node}; [[ -x "$NODE" ]] || NODE=node
FOLLOW_GIVEUP=${FOLLOW_GIVEUP:-1800}

die() { echo "remote-release: $*" >&2; exit 1; }
[[ -r "$ENVF" ]] || die "no env file $ENVF (see the header; its location is in the private facts sheet)"
SHIP=(LIVE_TAG SERVICE CONTAINER PROJECT_DIR COMPOSE_FILES DB_IN_CONTAINER BACKUP_DIR_IN_CONTAINER HEALTHZ READY_SECS
  WATCH_MIN WATCH_EVERY MIN_FREE_GIB MIN_UPTIME UP_SECS POSTDEPLOY_ARGS PY)
unset "${SHIP[@]}" STATE_DIR  # only the env file decides what the box gets, never a variable this shell exported
# shellcheck source=/dev/null
. "$ENVF"
for k in NEW_SSH PROJECT_DIR COMPOSE_FILES SERVICE CONTAINER LIVE_TAG; do [[ -n "${!k:-}" ]] || die "$ENVF sets no $k"; done
STATE_DIR=${STATE_DIR:-.local/state/static-release}; PHONE=${PHONE:-yes}
# The longest a run can take: ready wait + watch, the rollback's own ready wait, plus 15 min for the backup,
# postdeploy-check and recreates.
FOLLOW_DEADLINE=${FOLLOW_DEADLINE:-$(( 2 * ${READY_SECS:-180} + ${WATCH_MIN:-10} * ${WATCH_EVERY:-60} + 900 ))}
# shellcheck disable=SC2086  # SSH_OPTS is a list of options
rs() { ssh ${SSH_OPTS:-} -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=5 -o ServerAliveCountMax=3 \
  "$NEW_SSH" "$@"; }
phone() {
  [[ "$PHONE" == yes ]] || return 0
  "$NODE" "$HOME/<private checkout>" --title "$1" "$2" >/dev/null 2>&1 || echo "remote-release: phone failed" >&2
}
q() { printf '%q' "$1"; }

follow() {  # follow RUN's log until its phase is final; exit with the run's code (2nd arg: released is not final yet)
  local run=$1 again=${2:-} seen=0 lost=0 lost_at=0 out n ph end=$((SECONDS + FOLLOW_DEADLINE)) dead_at=0
  while :; do
    (( SECONDS >= end )) && { echo "remote-release: no end after ${FOLLOW_DEADLINE}s; ask --status" >&2; return 4; }
    # alive = the pid is still a release-on-host.sh (after a reboot a bare pid can belong to anything)
    if out=$(rs "n=\$(wc -l < $(q "$run")/log 2>/dev/null || echo 0); a=dead;
                 for p in \$(cat $(q "$run")/pid $(q "$run")/recover-pid 2>/dev/null); do
                   grep -qs release-on-host /proc/\$p/cmdline && a=alive; done;
                 echo \"@@ \$n \$(cat $(q "$run")/phase 2>/dev/null || echo -) \$a\";
                 tail -n +$((seen + 1)) $(q "$run")/log 2>/dev/null | head -n \$((n - $seen))"); then
      (( lost > 0 )) && echo "remote-release: link back after $((SECONDS - lost_at)) s"
      lost=0
      read -r _ n ph alive <<< "$(head -n 1 <<< "$out")"
      [[ -n "$n" ]] && (( n > seen )) && { tail -n +2 <<< "$out"; seen=$n; }
      case $ph in
        released) [[ -z "$again" ]] && return 0
          # --rollback: the runner flips it to rolling-back at once; a dead or refused one leaves released
          if [[ "$alive" == alive ]]; then dead_at=0; elif (( dead_at == 0 )); then dead_at=$SECONDS
          elif (( SECONDS - dead_at >= 30 )); then
            echo "remote-release: the rollback did not start or was refused (see its log above)" >&2; return 1; fi;;
        rolled-back) return 9;; rollback-failed) return 8;; refused|abandoned) return 1;;
        -) # not started yet; a runner that never wrote a phase within 30 s died
          if [[ "$alive" == alive ]]; then dead_at=0; elif (( dead_at == 0 )); then dead_at=$SECONDS
          elif (( SECONDS - dead_at >= 30 )); then
            echo "remote-release: the runner never started; ask --status before anything else" >&2; return 5; fi;;
        *) [[ "$alive" == dead ]] && { echo "remote-release: the runner on the box died at phase $ph;" \
             "run remote-release.sh --recover (it puts the old image back)" >&2; return 5; };;
      esac
    else
      (( lost == 0 )) && lost_at=$SECONDS && echo "remote-release: lost the link to the box; the release goes on there by itself (it ends" \
        "fully old or fully new); reconnecting"
      lost=$((lost + 1))
      (( SECONDS - lost_at >= FOLLOW_GIVEUP )) && { echo "remote-release: no link for ${FOLLOW_GIVEUP}s; ask --status later" >&2
        return 4; }
    fi
    sleep 10
  done
}
# The literal words of the app's routes, prefixes and mounts: the only path segments a kept 5xx line shows (#169).
route_words() {
  grep -rhoE '(@[a-z_]+\.(get|post|put|delete|patch|api_route|websocket)\(|prefix=|mount\()"[^"]+' "$HERE/../../app" |
    grep -oE '"[^"]+' | tr -d '"' | tr '/' '\n' | grep -E '^[a-z][a-z0-9._-]*$' | sort -u | tr '\n' ' '
}
latest() { rs "ls -1d $(q "$STATE_DIR")/*/ 2>/dev/null | tail -n 1" | sed 's:/$::'; }
# The newest run that stopped between images (later refused runs do not hide it), else the newest run.
stranded() { rs "for d in \$(ls -1d $(q "$STATE_DIR")/*/ 2>/dev/null | sort -r); do
    case \$(cat \$d/phase 2>/dev/null) in tagging|tagged|up|verified|watching|rolling-back) echo \${d%/}; exit;; esac; done" ; }
outcome() {  # phone + exit code for a finished run
  local rc=$1 run=$2 res
  res=$(rs "cat $(q "$run")/result 2>/dev/null" || echo "(result unreadable)")
  case $rc in
    0) phone "Static: released $3" "$res";;
    9) phone "Static: release rolled back" "$res";;
    8) phone "Static: ROLLBACK FAILED" "$res -- production needs a person now";;
    5) phone "Static: release runner DIED" "The runner stopped during $3 at a half-way phase. Run remote-release.sh --recover now.";;
    4) phone "Static: release, link lost" "Lost SSH to the box during $3; it finishes there by itself. Run remote-release.sh --status.";;
    *) phone "Static: release refused" "$res";;
  esac
  echo "remote-release: $res (exit $rc)"
  # The 5xx and new ERROR/WARNING lines the run kept (#169): path patterns and logger + message only.
  rs "bash $(q "$run")/release-on-host.sh lines $(q "$run")" 2>/dev/null | sed 's/^/remote-release: /'
  exit "$rc"
}

case ${1:-} in
--status) run=$(latest); [[ -n "$run" ]] || die "no runs on the box"
  echo "run $run"; rs "bash $(q "$run")/release-on-host.sh status $(q "$run")"; exit;;
--recover) run=$(stranded); [[ -n "$run" ]] || run=$(latest); [[ -n "$run" ]] || die "no runs on the box"
  ph=$(rs "cat $(q "$run")/phase 2>/dev/null")
  case $ph in released|rolled-back|rollback-failed|refused|abandoned)
    echo "remote-release: nothing to recover; the latest run $run ended $ph"; exit 0;; esac
  rs "setsid -f bash $(q "$run")/release-on-host.sh recover $(q "$run") </dev/null >>$(q "$run")/log 2>&1" ||
    die "could not start recover"
  sleep 2; follow "$run"; outcome $? "$run" "recover";;
--rollback) run=$(rs "for d in \$(ls -1d $(q "$STATE_DIR")/*/ 2>/dev/null | sort -r); do
      [[ \$(cat \$d/phase 2>/dev/null) == released ]] && { echo \${d%/}; exit; }; done")
  [[ -n "$run" ]] || die "no released run on the box to roll back"
  echo "remote-release: rolling back $run"
  rs "setsid -f bash $(q "$run")/release-on-host.sh rollback $(q "$run") </dev/null >>$(q "$run")/log 2>&1" ||
    die "could not start the rollback"
  sleep 2; follow "$run" rollback; outcome $? "$run" "rollback";;
--image) [[ $# -ge 4 && "$3" == --receipt && -n "$4" ]] || die "usage: --image sha256:ID --receipt TEXT"
  ID=$2; GATE="receipt: $4"
  [[ "$ID" =~ ^sha256:[0-9a-f]{64}$ ]] || die "refused: --image takes a full sha256:ID";;
""|-*) die "usage: $0 SHA7 [ledger check args] | --image sha256:ID --receipt TEXT | --status | --recover | --rollback";;
*) sha7=$1; shift
  verdict=$(python3 "$HERE/../beta/ledger.py" check "$sha7" "$@") || die "refused: $verdict"
  ID=$(echo "$verdict" | python3 -c 'import json, sys; print(json.load(sys.stdin).get("image_id") or "")')
  [[ "$ID" =~ ^sha256:[0-9a-f]{64}$ ]] || die "refused: the ledger names no image id"
  GATE="beta ledger: $verdict";;
esac

# --- this PC: the gated image, by id
[[ "$(docker image inspect -f '{{.Id}}' "$ID" 2>/dev/null)" == "$ID" ]] || die "refused: $ID is not on this PC"
SHA=$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$ID")
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || die "refused: the image's revision label is '${SHA}'"
[[ -z "${sha7:-}" || "$SHA" == "$sha7"* ]] || die "refused: the image is $SHA, not $sha7"
SHA7=${SHA:0:7}
# The same format as fingerprint() in release-on-host.sh; the box recomputes it and refuses on any difference.
FP=$(docker image inspect -f '{{json .RootFS.Layers}}{{json .Config.Env}}{{json .Config.Entrypoint}}{{json .Config.Cmd}}
{{- json .Config.Labels}}{{json .Config.Healthcheck}}{{json .Config.User}}{{json .Config.WorkingDir}}
{{- json .Config.ExposedPorts}}{{json .Config.Volumes}}' "$ID" | sha256sum | cut -d' ' -f1)
echo "remote-release: $SHA7 $ID fingerprint ${FP:0:12} ($GATE)"

# --- the box: reachable, and a detached run survives this SSH session ending
rs true || die "refused: no SSH to the box ($NEW_SSH)"
kup=$(rs "busctl get-property org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager \
  KillUserProcesses 2>/dev/null; loginctl show-user \"\$USER\" -p Linger --value 2>/dev/null")
[[ "$kup" == *"b true"* && "$kup" != *yes* ]] &&
  die "refused: logind kills this user's processes at logout and Linger is off; enable linger for the SSH user"

# --- run folder: runner + postdeploy-check + params
TMP=$(mktemp -d) || die "refused: mktemp failed"; trap 'rm -rf -- "$TMP"' EXIT
cp "$HERE/release-on-host.sh" "$HERE/../postdeploy-check.py" "$TMP/"
{ for k in FP SHA "${SHIP[@]}"; do
    case $k in FP) v=$FP;; SHA) v=$SHA;; *) v=${!k:-};; esac
    [[ -n "$v" ]] && printf '%s=%q\n' "$k" "$v"
  done; printf 'GATE=%q\n' "gate image $ID; $GATE"; printf 'ROUTE_WORDS=%q\n' "$(route_words)"; } > "$TMP/params"
RUN=$STATE_DIR/$(date -u +%Y%m%d%H%M%S)-$SHA7
tar -C "$TMP" -cf - . | rs "mkdir -p $(q "$RUN") && tar -C $(q "$RUN") -xf -" || die "refused: could not copy the runner"
find_box() { rs "bash $(q "$RUN")/release-on-host.sh find $(q "$RUN")"; }

# --- ship, unless the box has it already
if [[ -z "$(find_box)" ]]; then
  echo "remote-release: shipping $(docker image inspect -f '{{.Size}}' "$ID" | awk '{printf "%.0f MB", $1/1e6}')"
  t=$SECONDS; docker save "$ID" | rs docker load >/dev/null || die "refused: docker load on the box failed"
  echo "remote-release: shipped in $((SECONDS - t)) s"
fi
BOXID=$(find_box); [[ -n "$BOXID" ]] || die "refused: the box has no image with revision $SHA7 and fingerprint ${FP:0:12}"
echo "remote-release: the box knows it as $BOXID"
phone "Static: releasing $SHA7" "Releasing $SHA7 to the production box now ($(cut -c1-80 <<< "$GATE"))."
# A failure here can be the link dropping after the runner started: report it as lost contact (4), never "refused"
rs "setsid -f bash $(q "$RUN")/release-on-host.sh run $(q "$RUN") </dev/null >$(q "$RUN")/log 2>&1" || {
  echo "remote-release: could not confirm the runner started; ask --status before anything else" >&2
  outcome 4 "$RUN" "$SHA7"; }
echo "remote-release: running on the box in $RUN"
sleep 2; follow "$RUN"; outcome $? "$RUN" "$SHA7"
