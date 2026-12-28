#!/bin/bash
# release-on-host.sh run|recover|rollback|status|find RUN_DIR -- the half of a release that runs ON the production box (Q9 in
# docs/SERVER-MOVE.md). remote-release.sh copies it, postdeploy-check.py and a params file into RUN_DIR on the box and
# starts it detached (setsid), so a dropped SSH link can't stop it halfway: it finishes on its own, released or rolled
# back. Every Docker command runs here, against the local daemon; nothing reads this script's caller.
#
# The candidate is named by SHA (its revision label) and FP, a fingerprint of its layers and run config (fingerprint
# below). Not by image id: a classic Docker store ids an image by its config, the containerd store (a fresh Docker 29
# install) by its manifest, so the same image has two ids on two hosts.
# find: print the id this box knows the candidate by (empty: not here; the PC ships it).
# run: refuse unless the live container runs the image LIVE_TAG names and the candidate is here -> back up the
#   database (SQLite's online backup, inside the container) -> tag the old image before-SHA7-TS -> tag the candidate
#   release-SHA7, then LIVE_TAG -> recreate only SERVICE -> healthy + /healthz 200 + running image = candidate ->
#   postdeploy-check.py -> watch WATCH_MIN minutes. Any failure, a new 5xx or a new ERROR message: LIVE_TAG goes back to
#   the old image, SERVICE is recreated and checked, and the run ends "rolled-back" (exit 9).
#   One exception (lead, 2026-12-26, bugfinder #169): a 503 whose access line names refusal TranscodePending AND a
#   retry_after is the app's own "not ready yet, ask again in a second". It is counted and printed (pending_503) but
#   rolls back only when there are more than PENDING_MAX (10) in the watch, or when one session (the HLS session in
#   the path) gets PENDING_RUN (5) in a row with no 2xx after them. Every other 5xx, and a 503 without both fields,
#   rolls back on the first, as before. A 2xx folded out of the log (past 60 a minute for one sign-in and route) is
#   not seen, so the fold errs toward rolling back.
# recover: for a run that died itself (the box rebooted, someone killed it): if it got as far as moving LIVE_TAG, put
#   the old image back the same way; if not, the live image was never touched. Refuses while a run holds the lock.
# rollback: put a released run's old image back by hand, the same way as the automatic rollback (the desk's drill).
# status: the run's phase and its last lines.
# lines: what remote-release.sh prints after the result: the 5xx and new ERROR/WARNING lines the run kept, as path
#   patterns and logger + message only (no ids, names or titles).
#
# Evidence (bugfinder #169: the first remote release rolled back on one 5xx, and its line died with the container).
# The run folder keeps, owner-only (600): 5xx.lines and new-errors.lines (every 5xx access line and every ERROR or
# WARNING line whose message was not seen in the 24 h before, written each watch minute as found), and the
# container's own log before each recreate: container-before-60m.log (the old app's last 60 minutes, before the
# release's recreate) and container-since-t0.log (the new app's log since T0, before the rollback's recreate). The
# 5xx of the 60 minutes before the release are counted by path pattern and refusal and printed next to the watch
# counts: information only, the rollback rule is unchanged. Only the newest KEEP_RUNS (5) runs keep these files; the
# runner removes its own files by name from older runs, nothing else.
#
# The phase file walks start -> checked -> backed-up -> tagging -> tagged -> up -> verified -> watching -> one of
# released | rolled-back | rollback-failed | refused | abandoned. Only "tagging" to "watching" (MIDWAY) can leave the
# box between images; a TERM/INT/HUP there rolls back before exiting, and recover covers a kill -9 or a reboot.
# "tagging" is written before LIVE_TAG moves, so a run that dies at any point after the move is always seen as midway.
# The rollback never restores the database: migrations are additive, and the backup is there for a manual restore.
# It changes one setting (lead, 2026-12-26): an image older than the kept-copies guard (_kept_by_person in
# app/caretaker.py) would let auto_dedupe set aside a second copy someone asked to keep. So every rollback, automatic
# or by hand, moves LIVE_TAG back first (a failed tag leaves the current app running), then stops the app, remembers auto_dedupe (settings key caretaker:config) in STATE/auto-dedupe-restore, turns
# it off while the app is stopped, starts the old image and checks the old app reads it off. The next release puts
# the remembered value back once its new app is ready, if that app has the guard and nobody changed the setting since.
set -u
cmd=${1:-}; RUN=${2:-}
[[ -n "$RUN" && -f "$RUN/params" ]] || { echo "usage: $0 run|recover|rollback|status|find RUN_DIR (with RUN_DIR/params)" >&2
  exit 2; }
# shellcheck source=/dev/null
. "$RUN/params"
: "${FP:?}" "${SHA:?}" "${LIVE_TAG:?}" "${SERVICE:?}" "${CONTAINER:?}" "${PROJECT_DIR:?}" "${COMPOSE_FILES:?}"
DB_IN_CONTAINER=${DB_IN_CONTAINER:-/data/clearstream.sqlite3}
BACKUP_DIR_IN_CONTAINER=${BACKUP_DIR_IN_CONTAINER:-/data/release-backups}
HEALTHZ=${HEALTHZ:-http://127.0.0.1:8000/healthz}
READY_SECS=${READY_SECS:-180}; WATCH_MIN=${WATCH_MIN:-10}; WATCH_EVERY=${WATCH_EVERY:-60}
POSTDEPLOY_ARGS=${POSTDEPLOY_ARGS:-}; PY=${PY:-python3}
MIN_FREE_GIB=${MIN_FREE_GIB:-2}; MIN_UPTIME=${MIN_UPTIME:-120}; UP_SECS=${UP_SECS:-300}
DEDUPE_SECS=${DEDUPE_SECS:-75}  # each auto_dedupe write/read; a hang must not keep the app stopped
MIDWAY=" tagging tagged up verified watching rolling-back "
KEEP_RUNS=${KEEP_RUNS:-5}; ROUTE_WORDS=${ROUTE_WORDS:-}
PENDING_MAX=${PENDING_MAX:-10}; PENDING_RUN=${PENDING_RUN:-5}  # the pending-503 rule (judge in lines_py), lead 12-26
KEPT="5xx.lines new-errors.lines container-before-60m.log container-since-t0.log"  # the files KEEP_RUNS trims
SHA7=${SHA:0:7}
STATE=$(dirname "$RUN")

say() { echo "[$(date -u +%TZ)] $*"; }
phase() {  # a failed write is loud; the free-space check at "checked" keeps it from happening mid-release
  { echo "$1" > "$RUN/phase.tmp" && mv -f "$RUN/phase.tmp" "$RUN/phase"; } || say "WARNING: could not write phase $1"
  say "phase: $1"
}
finish() { phase "$1"; echo "$2" > "$RUN/result"; say "RESULT: $2"; rm -f "$RUN/pid"; exit "$3"; }
compose() {  # TIMEOUT (seconds) bounds it when set
  local f args=(--project-directory "$PROJECT_DIR")
  IFS=: read -ra fs <<< "$COMPOSE_FILES"; for f in "${fs[@]}"; do args+=(-f "$f"); done
  ${TIMEOUT:+timeout "$TIMEOUT"} docker compose "${args[@]}" "$@"
}
# Same text on both stores for the same image (remote-release.sh prints the same format on the PC).
fingerprint() {
  docker image inspect -f '{{json .RootFS.Layers}}{{json .Config.Env}}{{json .Config.Entrypoint}}{{json .Config.Cmd}}
{{- json .Config.Labels}}{{json .Config.Healthcheck}}{{json .Config.User}}{{json .Config.WorkingDir}}
{{- json .Config.ExposedPorts}}{{json .Config.Volumes}}' "$1" 2>/dev/null | sha256sum | cut -d' ' -f1
}
candidate() {
  local i
  for i in $(docker images -a -q --no-trunc --filter "label=org.opencontainers.image.revision=$SHA" | sort -u); do
    [[ "$(fingerprint "$i")" == "$FP" ]] && { echo "$i"; return 0; }
  done
  return 1
}
live() { docker inspect -f '{{.Image}}' "$CONTAINER" 2>/dev/null; }
up() {  # its exit code is compose's, not tail's
  TIMEOUT=$UP_SECS compose up -d --no-deps --no-build "$SERVICE" 2>&1 | tail -2
  return "${PIPESTATUS[0]}"
}
ready() {  # healthy + /healthz 200 from inside the container, within READY_SECS; stops early on unhealthy or exited
  local end=$((SECONDS + READY_SECS)) h c st
  while (( SECONDS < end )); do
    read -r st h <<< "$(docker inspect -f '{{.State.Status}} {{.State.Health.Status}}' "$CONTAINER" 2>/dev/null)"
    [[ "$h" == unhealthy || "$st" == exited || "$st" == dead ]] && { say "not ready: $st, health=$h"; return 1; }
    if [[ "$h" == healthy ]]; then
      c=$(docker exec "$CONTAINER" python -c "import urllib.request as u;print(u.urlopen('$HEALTHZ',timeout=5).status)" 2>/dev/null)
      [[ "$c" == 200 ]] && return 0
    fi
    sleep 3
  done
  say "not ready after ${READY_SECS}s (health=${h:-none})"; return 1
}
logs_since() { docker logs --since "$1" "$CONTAINER" 2>&1 | grep -v 'probe-postdeploy-'; }
# The app's JSON lines carry "logger" and "msg" (app/logging_setup.py). The desk's scripts grepped "message", which
# never matches, so their new-ERROR rollback could not fire.
errors_since() { logs_since "$1" | grep '"level": "ERROR"' | grep -o '"logger": "[^"]*", "msg": "[^"]*' | sort -u; }
# dedupe.py off DB (print the stored auto_dedupe, then store false) | restore DB VALUE (put VALUE back, unless the
# setting is no longer false: then someone changed it, keep theirs) | reads DB (on/off as the app's own config()
# reads it, else as stored; run from the app's folder). VALUE: a JSON value, or "absent" (the default applies).
dedupe_py() {  # bounded by DEDUPE_SECS (then KILL 5 s later): a timeout counts as a failed write
  timeout -k 5 "$DEDUPE_SECS" "$@" <<'PY'
import json, sqlite3, sys
mode, db = sys.argv[1], sys.argv[2]
KEY = "caretaker:config"


def stored(conn):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (KEY,)).fetchone()
    try:
        cfg = json.loads(row[0]) if row else {}
    except ValueError:
        cfg = {}
    return cfg if isinstance(cfg, dict) else {}


def put(conn, cfg):
    conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (KEY, json.dumps(cfg)))


if mode == "reads":
    class Db:
        def get_setting(self, key):
            c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
            row = c.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            c.close()
            return None if row is None else str(row[0])
    try:
        from app import caretaker
        on, how = caretaker.config(Db())["auto_dedupe"], "the app's own config()"
    except Exception as e:  # noqa: BLE001 -- say why, then read it the app's way: absent or unreadable = on
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
        on, how = stored(c).get("auto_dedupe", True) is not False, f"as stored ({type(e).__name__} from the app)"
    print(f"{'on' if on else 'off'} ({how})")
    sys.exit(0)
conn = sqlite3.connect(db, timeout=30, isolation_level=None)
conn.execute("BEGIN IMMEDIATE")
cfg = stored(conn)
if mode == "off":
    print("before=" + (json.dumps(cfg["auto_dedupe"]) if "auto_dedupe" in cfg else "absent"))
    cfg["auto_dedupe"] = False
    put(conn, cfg)
elif mode == "restore":
    want = sys.argv[3]
    if cfg.get("auto_dedupe", True) is not False:
        print(f"kept {json.dumps(cfg.get('auto_dedupe', True))}: changed by someone since the rollback")
    else:
        if want == "absent":
            cfg.pop("auto_dedupe", None)
        else:
            cfg["auto_dedupe"] = json.loads(want)
        put(conn, cfg)
        print(f"restored {want}")
conn.execute("COMMIT")
PY
}
DEDUPE_NOTE=""
# Before the old image starts: stop the app, remember auto_dedupe, turn it off. The write runs in a throwaway
# container of the old image with the app's volumes (no network) while the app is stopped; if that fails, it runs
# in the old app right after it starts (dedupe_check), before its caretaker's first pass. Each write is bounded by
# DEDUPE_SECS, so a hang takes the late-write path instead of keeping the app stopped.
dedupe_off() {
  local out user
  TIMEOUT=$UP_SECS compose stop "$SERVICE" > /dev/null 2>&1 || say "WARNING: compose stop rc=$? before the auto_dedupe write"
  docker rm -f "$CONTAINER-dedupe-off" > /dev/null 2>&1  # a leftover of a killed run would block the name
  # The app's own user (compose user: PUID:PGID), not the image's: /data is 0700 for it (drill 12-26: without it,
  # "unable to open database file" every time, so every rollback took the late write).
  user=$(docker inspect -f '{{.Config.User}}' "$CONTAINER" 2> /dev/null)
  out=$(dedupe_py docker run --rm -i --name "$CONTAINER-dedupe-off" ${user:+--user "$user"} --network none \
    --volumes-from "$CONTAINER" --entrypoint python "$OLD" - off "$DB_IN_CONTAINER" 2>&1)
  dedupe_keep "$out" && DEDUPE_OFF=stopped || {
    DEDUPE_OFF=""; docker rm -f "$CONTAINER-dedupe-off" > /dev/null 2>&1  # a timed-out one must not write later
    say "auto_dedupe: the stopped write failed or timed out ($(tail -1 <<< "$out" | cut -c1-120)); writing it in the old app once it starts"; }
}
dedupe_keep() {  # remember the value from "before=V" (a pending one from an earlier rollback wins over our own false)
  local v keep=$STATE/auto-dedupe-restore
  [[ "$1" =~ (^|$'\n')before=([^$'\n']+) ]] || return 1
  v=${BASH_REMATCH[2]}
  [[ -s "$keep" && "$v" == false ]] || echo "$v" > "$keep"
  say "auto_dedupe was $v; set off (remembered: $(cat "$keep" 2>/dev/null))"
}
dedupe_check() {  # after the old image is ready: the late write if needed, then what the old app reads; sets DEDUPE_NOTE
  local out reads
  if [[ -z "$DEDUPE_OFF" ]]; then
    out=$(dedupe_py docker exec -i "$CONTAINER" python - off "$DB_IN_CONTAINER" 2>&1)
    dedupe_keep "$out" && DEDUPE_OFF=late
  fi
  reads=$(dedupe_py docker exec -i "$CONTAINER" python - reads "$DB_IN_CONTAINER" 2>&1 | tail -1)
  if [[ "$reads" == off* ]]; then
    DEDUPE_NOTE="auto_dedupe off (was $(cat "$STATE/auto-dedupe-restore" 2>/dev/null || echo ?), set ${DEDUPE_OFF/stopped/while the app was stopped}; the old app reads $reads)"
  else
    DEDUPE_NOTE="WARNING auto_dedupe NOT confirmed off (old app reads: ${reads:-nothing}); turn off Remove extra copies in Caretaker by hand"
  fi
  say "$DEDUPE_NOTE"
}
# After a release's new app is ready: put a remembered value back, only if this app has the kept-copies guard.
dedupe_forward() {
  local keep=$STATE/auto-dedupe-restore v out
  [[ -s "$keep" ]] || return 0
  v=$(cat "$keep")
  if ! timeout -k 5 "$DEDUPE_SECS" docker exec "$CONTAINER" grep -qs _kept_by_person app/caretaker.py; then
    DEDUPE_NOTE="auto_dedupe stays off (remembered $v): $SHA7 has no kept-copies guard"
  else
    out=$(dedupe_py docker exec -i "$CONTAINER" python - restore "$DB_IN_CONTAINER" "$v" 2>&1 | tail -1)
    if [[ "$out" == restored* || "$out" == kept* ]]; then
      mv -f "$keep" "$RUN/auto-dedupe-restored"; DEDUPE_NOTE="auto_dedupe $out"
    else
      DEDUPE_NOTE="WARNING auto_dedupe not restored (${out:-no answer}); still remembered: $v"
    fi
  fi
  say "$DEDUPE_NOTE"
}
# lines.py MODE ...: split FILE (5xx by status, method, path pattern and refusal, one line) | keep FILE PRE (write
# 5xx.lines and new-errors.lines from FILE, a log since T0) | show (the kept lines, patterns only). Paths become
# patterns: a number is {n}, a segment that is not a word of the app's routes (ROUTE_WORDS) is {…}.
lines_py() {
  ROUTE_WORDS=$ROUTE_WORDS RUN=$RUN PENDING_MAX=$PENDING_MAX PENDING_RUN=$PENDING_RUN "$PY" -I - "$@" <<'PY'
import json, os, re, sys
words = set(os.environ["ROUTE_WORDS"].split())
run = os.environ["RUN"]
KEY = re.compile(r'"logger": "[^"]*", "msg": "[^"]*')


def parse(line):
    try:
        j = json.loads(line)
    except ValueError:
        return None
    return j if isinstance(j, dict) else None


def pattern(path):
    segs = str(path).split("?")[0].split("/")[1:9]
    return "/" + "/".join("{n}" if s.isdigit() else s if s in words else "{…}" for s in segs)


def five(j):
    st = j.get("status")
    return isinstance(st, int) and 500 <= st <= 599


def group(j):
    ref = re.sub(r"[^A-Za-z_-]", "", str(j.get("refusal") or ""))[:30].strip("-")
    method = re.sub(r"[^A-Z]", "", str(j.get("method", "?")))[:8]
    return f"{j['status']} {method} {pattern(j.get('path', ''))}" + (f" refusal={ref}" if ref else "")


def split(fn):
    counts = {}
    for line in open(fn, errors="replace"):
        j = parse(line)
        if j and five(j):
            counts[group(j)] = counts.get(group(j), 0) + 1
    top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    shown = "; ".join(f"{k} x{n}" for k, n in top[:8]) + (f"; +{len(top) - 8} more" if len(top) > 8 else "")
    print(f"{sum(counts.values())}" + (f" ({shown})" if top else ""))


def pending(j):
    """Our own "not ready yet, ask again in a second": a 503 whose line names refusal TranscodePending AND a
    Retry-After. A 503 without both fields is any other 5xx."""
    return (j.get("status") == 503 and j.get("refusal") == "TranscodePending"
            and str(j.get("retry_after") or "-") not in ("-", ""))


def asker(j):
    """Whose asks a run of pending 503s is: the HLS session in the path, else the client and the path pattern."""
    m = re.match(r"/api/media/hls/([^/?]+)/", str(j.get("path", "")))
    return "hls:" + m.group(1) if m else f"{j.get('client')} {pattern(j.get('path', ''))}"


def judge(fn):
    """VERDICT|5XX|PENDING|REASON for the log since T0. roll on the first 5xx that is not pending, on more than
    PENDING_MAX pending 503s, or on PENDING_RUN pending 503s in a row for one session with no 2xx after them."""
    n5, np, other, streak = 0, 0, None, {}
    for line in open(fn, errors="replace"):
        j = parse(line)
        st = j.get("status") if j else None
        if not isinstance(st, int):
            continue
        if five(j):
            n5 += 1
            if not pending(j):
                other = other or group(j)
                continue
            np += 1
            k = asker(j)
            streak[k] = streak.get(k, 0) + 1
        elif 200 <= st <= 299 and asker(j) in streak:
            streak[asker(j)] = 0
    worst = max(streak.values(), default=0)
    pmax, prun = int(os.environ.get("PENDING_MAX", "10")), int(os.environ.get("PENDING_RUN", "5"))
    if other:
        why = f"new 5xx since the release: {n5} (not a pending 503: {other})"
    elif np > pmax:
        why = f"pending 503s (TranscodePending): {np} in the watch, more than {pmax}"
    elif worst >= prun:
        why = f"one session got {worst} pending 503s (TranscodePending) in a row with no 200 after them"
    else:
        why = ""
    print(f"{'roll' if why else 'ok'}|{n5}|{np}|{why}")


def write(name, lines):
    """Add LINES to RUN/NAME, never dropping a line kept before (a rollback's log save can come back empty)."""
    path = os.path.join(run, name)
    old = open(path, errors="replace").readlines() if os.path.exists(path) else []
    seen = set(old)
    lines = old + [x for x in lines if x not in seen and not seen.add(x)]
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.writelines(lines)
    os.replace(tmp, path)


def keep(fn, pre):
    seen = set(open(pre).read().splitlines()) if os.path.exists(pre) else set()
    fives, new = [], []
    for line in open(fn, errors="replace"):
        j = parse(line)
        if not j:
            continue
        if five(j):
            fives.append(line)
        elif j.get("level") in ("ERROR", "WARNING"):
            m = KEY.search(line)
            if not m or m.group(0) not in seen:
                new.append(line)
    write("5xx.lines", fives)
    write("new-errors.lines", new)


def scrub(msg):
    """The fixed part of a message: before its first ": " (where a reason or exception text starts), without paths,
    quoted text or numbers."""
    msg = re.sub(r"(/[^\s/'\"]+)+/?", "<path>", str(msg).split(": ")[0])
    return re.sub(r"\d+", "{n}", re.sub(r"'[^']*'|\"[^\"]*\"", "'…'", msg))[:80]


def show():
    for name in ("5xx.lines", "new-errors.lines"):
        fn = os.path.join(run, name)
        rows = [j for j in map(parse, open(fn, errors="replace")) if j] if os.path.exists(fn) else []
        print(f"{name}: {len(rows)}" + ("" if rows else " (none kept)"))
        for j in rows[:20]:
            ts = str(j.get("ts", ""))[11:19]
            print("  " + ts + " " + (group(j) if five(j) else f"{j.get('level')} {str(j.get('logger', ''))[:40]}: {scrub(j.get('msg', ''))}"))
        if len(rows) > 20:
            print(f"  … {len(rows) - 20} more in {fn}")


mode = sys.argv[1]
if mode == "split":
    split(sys.argv[2])
elif mode == "keep":
    keep(sys.argv[2], sys.argv[3])
elif mode == "show":
    show()
elif mode == "judge":
    judge(sys.argv[2])
PY
}
save_log() {  # save_log NAME SINCE: the container's own log (both streams, probes too), owner-only, before a recreate
  ( umask 077; docker logs --since "$2" "$CONTAINER" > "$RUN/$1" 2>&1 ) || say "WARNING: could not save $1"
  say "saved $1 ($(wc -l < "$RUN/$1" 2>/dev/null || echo 0) lines)"
}
watch_lines() {  # this minute's view of the log since T0: kept lines updated, counts printed by the watch
  ( umask 077; logs_since "$T0" > "$RUN/w.cur" )
  lines_py keep "$RUN/w.cur" "$RUN/ew.pre" || say "WARNING: could not write the kept lines"
}

rollback() {  # LIVE_TAG back to the old image with auto_dedupe off, recreate, check; never returns
  trap '' TERM INT HUP
  say "ROLLBACK: $1"
  echo "$1" > "$RUN/rollback-reason"
  phase rolling-back  # midway: a death from here is recovered by rolling back again
  T0=${T0:-$(cat "$RUN/t0" 2>/dev/null || echo 2h)}
  save_log container-since-t0.log "$T0"  # before the recreate takes the new app's log with it (#169)
  grep -v 'probe-postdeploy-' "$RUN/container-since-t0.log" > "$RUN/w.cur" 2>/dev/null &&
    lines_py keep "$RUN/w.cur" "$RUN/ew.pre"
  rm -f "$RUN/w.cur"
  # Tag before the stop: a failed tag ends here with the current app still running, never with no app.
  docker tag "$OLD" "$LIVE_TAG" || finish rollback-failed "rollback-failed: could not re-tag $LIVE_TAG ($1)" 8
  dedupe_off
  up || say "compose up rc=$? during the rollback; checking the container anyway"
  if ready && [[ "$(live)" == "$OLD" ]]; then
    dedupe_check
    "$PY" "$RUN/postdeploy-check.py" --container "$CONTAINER" --health-wait 120 --json "$RUN/pd-rollback.json" \
      $POSTDEPLOY_ARGS > "$RUN/pd-rollback.out" 2>&1
    say "rollback postdeploy rc=$? (shown, not judged)"
    finish rolled-back "rolled-back: $1; live is the old image again ($OLD); $DEDUPE_NOTE" 9
  fi
  finish rollback-failed "rollback-failed: old image not healthy after rollback ($1); live=$(live)" 8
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
  # Liveness by the lock, not the pid: after a reboot the pid can belong to anything. A killed runner's last child
  # (a sleep, a docker call) can hold the lock a few seconds longer, so wait briefly.
  echo $$ > "$RUN/recover-pid"  # so the PC's follow sees it alive while it waits for the lock
  exec 9>>"$STATE/lock"
  flock -w 30 9 || { echo "recover: refused: a run still holds $STATE/lock (alive)" >&2; exit 1; }
  echo $$ > "$RUN/pid"
  ph=$(cat "$RUN/phase" 2>/dev/null || echo none)
  if [[ "$MIDWAY" == *" $ph "* ]]; then
    OLD=$(cat "$RUN/old-image"); rollback "recover: the run died at phase $ph"
  fi
  finish abandoned "abandoned at phase $ph: LIVE_TAG was never moved and nothing was recreated" 1;;
rollback)  # by hand, for a run that released: the old image back, like the automatic rollback
  ph=$(cat "$RUN/phase" 2>/dev/null || echo none)
  [[ "$ph" == released ]] || { echo "rollback: refused: the run ended $ph, not released" >&2; exit 1; }
  exec 9>>"$STATE/lock"
  flock -n 9 || { echo "rollback: refused: a run holds $STATE/lock" >&2; exit 1; }
  OLD=$(cat "$RUN/old-image" 2>/dev/null)
  [[ "$OLD" =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "rollback: refused: no old image recorded" >&2; exit 1; }
  if [[ -f "$RUN/new-image" && "$(live)" != "$(cat "$RUN/new-image")" ]]; then
    echo "rollback: refused: live is $(live), not this run's image; a later release changed it" >&2; exit 1
  fi
  [[ "$(live)" != "$OLD" ]] || { echo "rollback: refused: the old image is already live" >&2; exit 1; }
  docker image inspect "$OLD" > /dev/null 2>&1 || { echo "rollback: refused: the old image is not on this box" >&2; exit 1; }
  echo $$ > "$RUN/pid"
  rollback "rolled back by hand";;
find) candidate; exit 0;;
lines) lines_py show; exit 0;;
run) ;;
*) echo "usage: $0 run|recover|rollback|status|find|lines RUN_DIR" >&2; exit 2;;
esac

# ---- run
exec 9>>"$STATE/lock"
flock -n 9 || { echo "another release holds $STATE/lock" > "$RUN/result"; echo refused > "$RUN/phase"; exit 1; }
echo $$ > "$RUN/pid"
phase start
for d in "$STATE"/*/; do  # an earlier run that stopped between images must be recovered first. It can't be alive:
  d=${d%/}; [[ "$d" == "$RUN" || ! -f "$d/phase" ]] && continue  # this run holds the lock
  [[ "$MIDWAY" == *" $(cat "$d/phase") "* ]] &&
    finish refused "refused: $(basename "$d") died at phase $(cat "$d/phase"); run remote-release.sh --recover first" 1
done

IMAGE=$(candidate) || finish refused "refused: no image here with revision $SHA and fingerprint ${FP:0:12}" 1
OLD=$(live)
[[ "$OLD" =~ ^sha256:[0-9a-f]{64}$ ]] || finish refused "refused: no running $CONTAINER" 1
[[ "$OLD" != "$IMAGE" ]] || finish refused "refused: $SHA7 is already live" 1
echo "$IMAGE" > "$RUN/new-image" || finish refused "refused: cannot write $RUN" 1
[[ "$(docker image inspect -f '{{.Id}}' "$LIVE_TAG" 2>/dev/null)" == "$OLD" ]] ||
  finish refused "refused: $LIVE_TAG does not name the running image; fix that by hand first" 1
echo "$OLD" > "$RUN/old-image" || finish refused "refused: cannot write $RUN" 1
compose config -q || finish refused "refused: compose config does not parse" 1
DROOT=$(docker info -f '{{.DockerRootDir}}' 2>/dev/null)
for d in "${DROOT:-/nonexistent}" "$STATE"; do  # room for the image, the logs and the phase writes
  g=$(df -P -BG "$d" 2>/dev/null | awk 'NR == 2 { print $4 }' | tr -dc 0-9)
  [[ -n "$g" ]] && (( g >= MIN_FREE_GIB )) || finish refused "refused: ${g:-?} GiB free at $d, need $MIN_FREE_GIB" 1
done
st=$(docker inspect -f '{{.State.StartedAt}}' "$CONTAINER"); age=$(( $(date +%s) - $(date -d "$st" +%s) ))
(( age >= MIN_UPTIME )) || finish refused "refused: $CONTAINER started ${age}s ago, under ${MIN_UPTIME}s; its \
once-a-minute errors are not in the baseline yet. Run the release again in 2 minutes" 1
say "live=$OLD health=$(docker inspect -f '{{.State.Health.Status}}' "$CONTAINER") candidate=$IMAGE ($SHA7)"
logs_since 10m > "$RUN/w.tmp"
say "pre 10m: 5xx=$(grep -c '"status": 5[0-9][0-9]' "$RUN/w.tmp") error=$(grep -c '"level": "ERROR"' "$RUN/w.tmp")"
rm -f "$RUN/w.tmp"
errors_since 24h > "$RUN/err.pre"; say "pre-24h ERROR messages: $(wc -l < "$RUN/err.pre")"
logs_since 24h | grep -E '"level": "(ERROR|WARNING)"' | grep -o '"logger": "[^"]*", "msg": "[^"]*' | sort -u > "$RUN/ew.pre"
# Only the newest KEEP_RUNS runs keep their logs; from older runs, this runner's own files by name, nothing else.
ls -1d "$STATE"/*/ 2>/dev/null | sort -r | tail -n +$((KEEP_RUNS + 1)) | while read -r d; do
  for f in $KEPT; do rm -f -- "${d%/}/$f"; done
done
phase checked

TS=$(date -u +%Y%m%d%H%M%S)
bk=$BACKUP_DIR_IN_CONTAINER/before-$SHA7-$TS.sqlite3
out=$(docker exec -i "$CONTAINER" python - "$DB_IN_CONTAINER" "$bk" <<'PY' 2>&1
import os, shutil, sqlite3, sys
src, dst = sys.argv[1], sys.argv[2]
os.umask(0o077)  # the backup holds the whole database: owner-only
os.makedirs(os.path.dirname(dst), mode=0o700, exist_ok=True)
size = sum(os.path.getsize(src + s) for s in ("", "-wal") if os.path.exists(src + s))
free = shutil.disk_usage(os.path.dirname(dst)).free
if free < 2 * size + (1 << 30):
    sys.exit(f"only {free >> 20} MiB free for a {size >> 20} MiB database")
part = dst + ".part"  # only a checked backup gets its real name
s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
d = sqlite3.connect(part)
s.backup(d)
s.close()
ok = d.execute("PRAGMA integrity_check").fetchone()[0]
d.close()
if ok != "ok":
    os.remove(part)
    sys.exit(f"backup integrity: {ok}")
os.chmod(part, 0o600)
os.replace(part, dst)
print(f"{ok} {os.path.getsize(dst)}")
PY
)
rc=$?  # "ok BYTES" or it did not happen (without -i, python reads no script and says nothing)
[[ $rc -eq 0 && "$out" =~ ^ok\ [0-9]+$ ]] || finish refused "refused: database backup failed: $(echo "${out:-no output}" | tail -1)" 1
echo "$bk" > "$RUN/backup"; say "backup $bk: $out"
phase backed-up

trap 'rollback "stopped by a signal"' TERM INT HUP
BT=clearstream-nas:before-$SHA7-$TS
docker tag "$OLD" "$BT" && docker tag "$IMAGE" "clearstream-nas:release-$SHA7" || finish refused "refused: docker tag failed" 1
echo "$BT" > "$RUN/before-tag"
T0=$(date -u +%Y-%m-%dT%H:%M:%SZ); echo "$T0" > "$RUN/t0"
save_log container-before-60m.log 60m  # the old app's last hour, before its container goes (#169)
grep -v 'probe-postdeploy-' "$RUN/container-before-60m.log" > "$RUN/w.pre60" 2>/dev/null
PRE60=$(lines_py split "$RUN/w.pre60"); rm -f "$RUN/w.pre60"
say "pre 60m 5xx: ${PRE60:-?} (information only; it does not change the rollback rule)"
phase tagging  # before LIVE_TAG moves: a death from here on is midway, and recover puts the old image back
docker tag "$IMAGE" "$LIVE_TAG" || rollback "docker tag $LIVE_TAG failed"
phase tagged
up || rollback "compose up failed (rc $?)"
phase up
ready || rollback "not healthy + /healthz 200 within ${READY_SECS}s"
[[ "$(live)" == "$IMAGE" ]] || rollback "running image is $(live), not the candidate"
say "healthy + /healthz 200 on $SHA7"
dedupe_forward
"$PY" "$RUN/postdeploy-check.py" --container "$CONTAINER" --revision "$SHA" --health-wait 120 --json "$RUN/pd.json" \
  $POSTDEPLOY_ARGS > "$RUN/pd.out" 2>&1
rc=$?; say "postdeploy rc=$rc"; tail -n 3 "$RUN/pd.out"
[[ $rc -eq 0 ]] || rollback "postdeploy-check rc=$rc"
phase verified

phase watching
for ((m = 1; m <= WATCH_MIN; m++)); do
  sleep "$WATCH_EVERY" 9>&- & wait $!  # a TERM rolls back now, not after the sleep; the sleep doesn't hold the lock
  [[ "$(docker inspect -f '{{.Image}} {{.State.Health.Status}}' "$CONTAINER" 2>/dev/null)" == "$IMAGE healthy" ]] ||
    rollback "container not healthy or image changed at watch $m"
  watch_lines
  IFS='|' read -r verdict n5 np why <<< "$(lines_py judge "$RUN/w.cur")"
  if [[ $verdict != ok && $verdict != roll ]]; then  # the judge failed: today's rule, any 5xx rolls back
    n5=$(grep -c '"status": 5[0-9][0-9]' "$RUN/w.cur"); np=?; why="new 5xx since the release: $n5 (not judged)"
    (( n5 > 0 )) && verdict=roll || verdict=ok
  fi
  grep '"level": "ERROR"' "$RUN/w.cur" | grep -o '"logger": "[^"]*", "msg": "[^"]*' | sort -u > "$RUN/err.new"
  nn=$(comm -23 "$RUN/err.new" "$RUN/err.pre" | wc -l)
  say "watch $m/$WATCH_MIN: 5xx=$n5 new_error_messages=$nn pending_503=$np | pre 60m 5xx: ${PRE60%% (*}"
  (( n5 > 0 )) && say "watch 5xx: $(lines_py split "$RUN/w.cur")"
  rm -f "$RUN/w.cur"
  [[ $verdict == roll ]] && rollback "$why"
  (( nn > 0 )) && rollback "new ERROR message: $(comm -23 "$RUN/err.new" "$RUN/err.pre" | head -1 | cut -c1-100)"
done
trap - TERM INT HUP
finish released "released $SHA7 ($IMAGE); rollback image $BT; backup $bk${DEDUPE_NOTE:+; $DEDUPE_NOTE}" 0
