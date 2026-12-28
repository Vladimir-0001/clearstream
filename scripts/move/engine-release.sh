#!/bin/bash
# engine-release.sh -- put one gated ENGINE image on the production box over SSH (docs/OPENING-ENGINE.md
# "Releasing a new engine"). remote-release.sh releases only the app; this recreates only the engine's container.
#
#   engine-release.sh clearstream-engine:<12 hex> --receipt TEXT    the image scripts/ci/build-engine-image.sh --tag
#                                                                   built and the gate passed; TEXT names that gate
#   engine-release.sh clearstream-engine:dfa9559e6662 --receipt TEXT   a rollback is the same command with the old tag
#   engine-release.sh --status | --recover                          the box's latest run; recover one that died midway
#
# From this PC: fingerprint the image (layers + run config, the format release-on-host.sh uses), copy
# engine-on-host.sh and a params file into a new run folder on the box, ship the image (docker save | ssh docker load)
# unless the box already has it under that tag with that fingerprint, start the runner there with setsid and follow
# its log. The runner edits the one compose line that names the engine's image, recreates only that service
# (--no-deps: gluetun, qBittorrent and the app keep running), checks the restart restored every torrent and watches,
# and puts the old image back on any failure. Exit codes as remote-release.sh: released 0, rolled-back 9,
# rollback-failed 8, refused/abandoned 1 (nothing was recreated), 4 lost contact (the run goes on: --status later),
# 5 the runner died (--recover).
#
# The box comes from the same private env file as remote-release.sh (RELEASE_ENV, default
# ~/.local/state/clearstream/private/release-new.env): NEW_SSH, SSH_OPTS, PROJECT_DIR, COMPOSE_FILES, PY. Its app
# settings (SERVICE, CONTAINER, LIVE_TAG, ...) are not used here. Optional there or in ENGINE_ENV: ENGINE_SERVICE
# (opening-engine), ENGINE_CONTAINER (clearstream-engine), ENGINE_READY_SECS (120), ENGINE_SETTLE_SECS (90),
# ENGINE_WATCH_MIN (3), ENGINE_WATCH_EVERY (60), ENGINE_RECHECK_SECS (600: after the watch, how long to wait for a
# torrent still re-verifying before the final lost-bytes count), ENGINE_UP_SECS (300), MIN_FREE_GIB (2), ENGINE_STATE_DIR (on the box,
# default .local/state/static-engine-release under the SSH user's home), PHONE (yes).
# NEW_SSH=local runs the box half on this PC against this PC's Docker (the sandbox proof); nothing is shipped.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
ENVF=${RELEASE_ENV:-$HOME/.local/state/clearstream/private/release-new.env}
NODE=${NODE:-$HOME/.local/bin/node}; [[ -x "$NODE" ]] || NODE=node
FOLLOW_GIVEUP=${FOLLOW_GIVEUP:-1800}

die() { echo "engine-release: $*" >&2; exit 1; }
[[ -r "$ENVF" ]] || die "no env file $ENVF (see the header; its location is in the private facts sheet)"
SHIP=(PROJECT_DIR COMPOSE_FILES ENGINE_SERVICE ENGINE_CONTAINER ENGINE_READY_SECS ENGINE_SETTLE_SECS ENGINE_WATCH_MIN
  ENGINE_WATCH_EVERY ENGINE_RECHECK_SECS ENGINE_UP_SECS MIN_FREE_GIB PY)
unset "${SHIP[@]}" ENGINE_STATE_DIR  # only the env file(s) decide what the box gets
# shellcheck source=/dev/null
. "$ENVF"
# shellcheck source=/dev/null
[[ -n "${ENGINE_ENV:-}" ]] && { [[ -r "$ENGINE_ENV" ]] || die "no ENGINE_ENV file $ENGINE_ENV"; . "$ENGINE_ENV"; }
for k in NEW_SSH PROJECT_DIR COMPOSE_FILES; do [[ -n "${!k:-}" ]] || die "the env file sets no $k"; done
STATE_DIR=${ENGINE_STATE_DIR:-.local/state/static-engine-release}; PHONE=${PHONE:-yes}
# The longest a run can take: ready wait twice (release + rollback), the settle, the watch, the recheck wait, plus
# 10 min of recreates, plus each count that may hang to its 30 s timeout past those waits (two before the stop, one at
# the end of each ready wait, of the settle and of the recheck wait, one per watch minute)
FOLLOW_DEADLINE=${FOLLOW_DEADLINE:-$(( 2 * ${ENGINE_READY_SECS:-120} + ${ENGINE_SETTLE_SECS:-90} \
  + ${ENGINE_WATCH_MIN:-3} * ${ENGINE_WATCH_EVERY:-60} + ${ENGINE_RECHECK_SECS:-600} + 600 \
  + (6 + ${ENGINE_WATCH_MIN:-3}) * 30 ))}
if [[ "$NEW_SSH" == local ]]; then
  rs() { (cd ~ && bash -c "$*"); }
else
  # shellcheck disable=SC2086  # SSH_OPTS is a list of options
  rs() { ssh ${SSH_OPTS:-} -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=5 -o ServerAliveCountMax=3 \
    "$NEW_SSH" "$@"; }
fi
phone() {
  [[ "$PHONE" == yes ]] || return 0
  "$NODE" "$HOME/<private checkout>" --title "$1" "$2" >/dev/null 2>&1 || echo "engine-release: phone failed" >&2
}
q() { printf '%q' "$1"; }

follow() {  # follow RUN's log until its phase is final; exit with the run's code
  local run=$1 seen=0 lost=0 lost_at=0 out n ph end=$((SECONDS + FOLLOW_DEADLINE)) dead_at=0
  while :; do
    (( SECONDS >= end )) && { echo "engine-release: no end after ${FOLLOW_DEADLINE}s; ask --status" >&2; return 4; }
    # alive = the pid is still an engine-on-host.sh (after a reboot a bare pid can belong to anything)
    if out=$(rs "n=\$(wc -l < $(q "$run")/log 2>/dev/null || echo 0); a=dead;
                 for p in \$(cat $(q "$run")/pid $(q "$run")/recover-pid 2>/dev/null); do
                   grep -qs engine-on-host /proc/\$p/cmdline && a=alive; done;
                 echo \"@@ \$n \$(cat $(q "$run")/phase 2>/dev/null || echo -) \$a\";
                 tail -n +$((seen + 1)) $(q "$run")/log 2>/dev/null | head -n \$((n - $seen))"); then
      (( lost > 0 )) && echo "engine-release: link back after $((SECONDS - lost_at)) s"
      lost=0
      read -r _ n ph alive <<< "$(head -n 1 <<< "$out")"
      [[ -n "$n" ]] && (( n > seen )) && { tail -n +2 <<< "$out"; seen=$n; }
      case $ph in
        released) return 0;; rolled-back) return 9;; rollback-failed) return 8;; refused|abandoned) return 1;;
        -) if [[ "$alive" == alive ]]; then dead_at=0; elif (( dead_at == 0 )); then dead_at=$SECONDS
           elif (( SECONDS - dead_at >= 30 )); then
             echo "engine-release: the runner never started; ask --status before anything else" >&2; return 5; fi;;
        *) [[ "$alive" == dead ]] && { echo "engine-release: the runner on the box died at phase $ph;" \
             "run engine-release.sh --recover (it puts the old engine back)" >&2; return 5; };;
      esac
    else
      (( lost == 0 )) && lost_at=$SECONDS && echo "engine-release: lost the link to the box; the release goes on there" \
        "by itself (it ends fully old or fully new); reconnecting"
      lost=$((lost + 1))
      (( SECONDS - lost_at >= FOLLOW_GIVEUP )) && { echo "engine-release: no link for ${FOLLOW_GIVEUP}s; ask --status later" >&2
        return 4; }
    fi
    sleep 5
  done
}
latest() { rs "ls -1d $(q "$STATE_DIR")/*/ 2>/dev/null | tail -n 1" | sed 's:/$::'; }
stranded() { rs "for d in \$(ls -1d $(q "$STATE_DIR")/*/ 2>/dev/null | sort -r); do
    case \$(cat \$d/phase 2>/dev/null) in editing|edited|up|ready|verified|watching) echo \${d%/}; exit;; esac; done"; }
outcome() {  # phone + exit code for a finished run; NOSTART=1: the runner may never have started
  local rc=$1 run=$2 res
  res=$(rs "cat $(q "$run")/result 2>/dev/null" || echo "(result unreadable)")
  case $rc in
    0) phone "Static: engine released $3" "$res";;
    9) phone "Static: engine release rolled back" "$res";;
    8) phone "Static: ENGINE ROLLBACK FAILED" "$res -- downloads need a person now";;
    5) phone "Static: engine runner DIED" "The engine runner stopped during $3 half-way. Run engine-release.sh --recover now.";;
    4) if [[ "${NOSTART:-}" == 1 ]]; then
         phone "Static: engine release, start unconfirmed" "Could not confirm the runner for $3 started; it may not be running. Run engine-release.sh --status before anything else."
       else
         phone "Static: engine release, link lost" "Lost SSH during $3; it finishes on the box by itself. Run engine-release.sh --status."
       fi;;
    *) phone "Static: engine release refused" "$res";;
  esac
  echo "engine-release: $res (exit $rc)"; exit "$rc"
}

case ${1:-} in
--status) run=$(latest); [[ -n "$run" ]] || die "no engine runs on the box"
  echo "run $run"; rs "bash $(q "$run")/engine-on-host.sh status $(q "$run")"; exit;;
--recover) run=$(stranded); [[ -n "$run" ]] || run=$(latest); [[ -n "$run" ]] || die "no engine runs on the box"
  ph=$(rs "cat $(q "$run")/phase 2>/dev/null")
  case $ph in released|rolled-back|rollback-failed|refused|abandoned)
    echo "engine-release: nothing to recover; the latest run $run ended $ph"; exit 0;; esac
  rs "setsid -f bash $(q "$run")/engine-on-host.sh recover $(q "$run") </dev/null >>$(q "$run")/log 2>&1" ||
    die "could not start recover"
  sleep 2; follow "$run"; outcome $? "$run" "recover";;
clearstream-engine:*) [[ $# -eq 3 && "$2" == --receipt && -n "$3" ]] ||
    die "usage: $0 clearstream-engine:<12 hex> --receipt TEXT"
  TAG=$1; GATE="receipt: $3"
  [[ "$TAG" =~ ^clearstream-engine:[0-9a-f]{12}$ ]] || die "refused: $TAG is not clearstream-engine:<12 hex>";;
*) die "usage: $0 clearstream-engine:<12 hex> --receipt TEXT | --status | --recover";;
esac

# --- this PC: the gated image, by tag; the box checks the fingerprint, never the id (image stores differ)
ID=$(docker image inspect -f '{{.Id}}' "$TAG" 2>/dev/null) || die "refused: $TAG is not on this PC"
FP=$(docker image inspect -f '{{json .RootFS.Layers}}{{json .Config.Env}}{{json .Config.Entrypoint}}{{json .Config.Cmd}}
{{- json .Config.Labels}}{{json .Config.Healthcheck}}{{json .Config.User}}{{json .Config.WorkingDir}}
{{- json .Config.ExposedPorts}}{{json .Config.Volumes}}' "$ID" | sha256sum | cut -d' ' -f1)
NEW12=${TAG##*:}
echo "engine-release: $TAG $ID fingerprint ${FP:0:12} ($GATE)"

# --- the box: reachable, and a detached run survives this SSH session ending
rs true || die "refused: no SSH to the box"
if [[ "$NEW_SSH" != local ]]; then
  kup=$(rs "busctl get-property org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager \
    KillUserProcesses 2>/dev/null; loginctl show-user \"\$USER\" -p Linger --value 2>/dev/null")
  [[ "$kup" == *"b true"* && "$kup" != *yes* ]] &&
    die "refused: logind kills this user's processes at logout and Linger is off; enable linger for the SSH user"
fi

# --- run folder: runner + params
TMP=$(mktemp -d) || die "refused: mktemp failed"; trap 'rm -rf -- "$TMP"' EXIT
cp "$HERE/engine-on-host.sh" "$TMP/"
{ for k in FP TAG "${SHIP[@]}"; do
    case $k in FP) v=$FP;; TAG) v=$TAG;; *) v=${!k:-};; esac
    [[ -n "$v" ]] && printf '%s=%q\n' "$k" "$v"
  done; printf 'GATE=%q\n' "engine $TAG $ID; $GATE"; } > "$TMP/params"
RUN=$STATE_DIR/$(date -u +%Y%m%d%H%M%S)-$NEW12
tar -C "$TMP" -cf - . | rs "mkdir -p -m 700 $(q "$RUN") && tar -C $(q "$RUN") -xf -" || die "refused: could not copy the runner"
find_box() { rs "bash $(q "$RUN")/engine-on-host.sh find $(q "$RUN")"; }

# --- ship, unless the box has it already
have=$(find_box)
[[ "$have" == other ]] && die "refused: the box's $TAG is a different image (fingerprint differs); retag one side first"
if [[ -z "$have" ]]; then
  [[ "$NEW_SSH" == local ]] && die "refused: local mode, but find did not see $TAG"
  echo "engine-release: shipping $(docker image inspect -f '{{.Size}}' "$ID" | awk '{printf "%.0f MB", $1/1e6}')"
  t=$SECONDS
  { docker save "$TAG" | rs docker load >/dev/null; } || die "refused: docker load on the box failed"
  echo "engine-release: shipped in $((SECONDS - t)) s"
fi
BOXID=$(find_box); [[ "$BOXID" =~ ^sha256: ]] || die "refused: the box has no $TAG with fingerprint ${FP:0:12}"
echo "engine-release: the box knows it as $BOXID"
phone "Static: engine $NEW12" "Putting engine $NEW12 on the production box now ($(cut -c1-80 <<< "$GATE"))."
rs "setsid -f bash $(q "$RUN")/engine-on-host.sh run $(q "$RUN") </dev/null >$(q "$RUN")/log 2>&1" || {
  echo "engine-release: could not confirm the runner started; ask --status before anything else" >&2
  NOSTART=1 outcome 4 "$RUN" "$NEW12"; }
echo "engine-release: running on the box in $RUN"
sleep 2; follow "$RUN"; outcome $? "$RUN" "$NEW12"
