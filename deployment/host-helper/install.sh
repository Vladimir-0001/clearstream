#!/usr/bin/env bash
# Install or update Clearstream's host helper and its first watchdog (docs/OPERATIONS.md "Health page: the host
# helper"). A deploy step for the desk or the lead, after the PR that carries it is merged (rules card, Never 4).
#
#   deployment/host-helper/install.sh            # install or update, start both
#   deployment/host-helper/install.sh --check    # say what it would do; change nothing
#   deployment/host-helper/install.sh --vpn-fixes=yes|no   # turn the automatic VPN/download fixes on or off
#   deployment/host-helper/uninstall.sh          # the undo
#
# It never edits production's compose file: the app's two mounts (the helper's socket folder and its token) are the
# hunk in docs/SECURITY.md "Day 30: the host helper", applied by the desk at the deploy that ships the Health page.
# Until then the page works read-only and says "Fix it needs the host helper".
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
INSTALL=$HOME/.config/clearstream/host-helper
UNITS=$HOME/.config/systemd/user
TOKEN=$HOME/.config/clearstream/secrets/helper-token
RUNDIR=$HOME/.local/state/clearstream/helper-run
STATE=$HOME/.local/state/clearstream/host-helper
CHECK=false
FIXES=  # --vpn-fixes=yes|no; empty: ask on a first install (a terminal only), keep as is on an update
for arg in "$@"; do
  case $arg in
    --check) CHECK=true ;;
    --vpn-fixes=yes|--vpn-fixes=no) FIXES=${arg#--vpn-fixes=} ;;
    *) echo "host-helper install: unknown option $arg (--check, --vpn-fixes=yes|no)"; exit 2 ;;
  esac
done

say() { echo "host-helper install: $*"; }
do_() { if $CHECK; then say "would run: $*"; else "$@"; fi; }
ENVF=$INSTALL/helper.env
# #554 r3 (the lead): a helper.env that is a link is refused before anything is copied or written (--check too), so
# no install is left half done; the switch is changed only in a plain file.
if [ -n "$FIXES" ] && [ -L "$ENVF" ]; then
  say "$ENVF is a link: nothing changed (make it a plain file, then run this again)"; exit 1
fi

[ "$(id -u)" -ne 0 ] || { say "run as the owner's account, not root"; exit 1; }
id -nG | tr ' ' '\n' | grep -qx docker || { say "this account is not in the docker group"; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { say "needs python3 3.10 or newer"; exit 1; }
python3 -I -m py_compile "$HERE/clearstream_helper.py"
# The rules are checked before anything is installed: a bad rules file would run no rule at all.
python3 -I -c 'import importlib.util as u, sys; s = u.spec_from_file_location("h", sys.argv[1]); m = u.module_from_spec(s)
s.loader.exec_module(m); m.load_rules(m.Path(sys.argv[2])); print("host-helper install: rules ok")' \
  "$HERE/clearstream_helper.py" "$HERE/rules.json"

# A first install is one with nothing of the helper's yet: only then does it ask (an update, production's included,
# never asks and never changes the switch unless --vpn-fixes says so). #554 review 1: any trace of an earlier install
# counts (its folder with helper.env, doors.env or keep-images.txt, a unit, the token: uninstall.sh keeps some).
FIRST=true
for left in "$INSTALL" "$TOKEN" "$UNITS/clearstream-helper.service" "$UNITS/clearstream-watchdog.service" \
    "$UNITS/clearstream-watchdog.timer"; do
  if [ -e "$left" ] || [ -L "$left" ]; then FIRST=false; fi
done
# Production's markers (a Compose project from ~/.config/clearstream, or promote.sh's before-* tags): never asked
# there, whatever else says; only an explicit --vpn-fixes changes it.
PRODUCTION=false
if docker ps -a --format '{{.Label "com.docker.compose.project.config_files"}}' 2>/dev/null \
    | grep -q "$HOME/.config/clearstream/" \
  || docker image ls --format '{{.Tag}}' 2>/dev/null | grep -q '^before-'; then
  PRODUCTION=true
fi
QUESTION="When downloads or the VPN get stuck, may Clearstream restart them for you? (recommended) [Y/n] "
# #554 review 2: a person at a terminal only (not `install.sh | tee log`, not CI)
ASK=false
if [ -z "$FIXES" ] && $FIRST && ! $PRODUCTION && [ -t 0 ] && [ -t 1 ] && [ -z "${CI:-}" ]; then ASK=true; fi

do_ install -d -m 700 "$INSTALL" "$RUNDIR" "$STATE" "$(dirname "$TOKEN")"
do_ install -m 644 "$HERE/clearstream_helper.py" "$HERE/rules.json" "$INSTALL/"
# The Connectors team's actions, when shipped: they act only where the unit sets CLEARSTREAM_COMPOSE_FILE, which this
# unit (production's) never does, so there they answer "not set up here".
if [ -f "$HERE/connector_actions.py" ]; then do_ install -m 644 "$HERE/connector_actions.py" "$INSTALL/"; fi
do_ install -m 644 "$HERE/clearstream-helper.service" "$HERE/clearstream-watchdog.service" \
  "$HERE/clearstream-watchdog.timer" "$UNITS/"
# The shared secret: made once (an update keeps it, so the running app's copy stays valid), 0600, never printed.
if [ -s "$TOKEN" ]; then
  say "token kept ($TOKEN)"
elif $CHECK; then
  say "would create a new token at $TOKEN (0600)"
else
  (umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > "$TOKEN")
  say "token created ($TOKEN, 0600)"
fi
# Day 31: the first-MB probe's two doors (rule outside-access-slow), kept out of Git (the public name is the owner's).
# A template once; an update keeps the filled-in file. Empty: that rule measures nothing.
if [ ! -e "$INSTALL/doors.env" ] && ! $CHECK; then
  (umask 077; printf '%s\n' "# The slow-tunnel rule (docs/SELF-HEALING.md \"outside-access-slow\"): fill all three" \
    "CLEARSTREAM_HELPER_PUBLIC_URL=" "CLEARSTREAM_HELPER_TAILNET_URL=" \
    "# The app's database, read-only, for its presence count (nobody watching): production's volumes/data file" \
    "CLEARSTREAM_HELPER_APP_DB=" > "$INSTALL/doors.env")
  say "doors.env template made ($INSTALL/doors.env): fill it to turn the slow-tunnel rule on"
fi
# #382 review B1: the images Clean up must never remove, whatever their age (the teams' test images); once, then
# the owner's file. The desk adds open PRs' gate images in ~/.local/state/clearstream/keep-images.d/*.txt.
if [ ! -e "$INSTALL/keep-images.txt" ] && ! $CHECK; then
  (umask 077; printf '%s\n' "# repo:tag (or a bare tag) per line: never removed by Clean up (docs/SELF-HEALING.md)" \
    "clearstream-nas:release-6d244b6" "clearstream-nas:release-6d244b6-l" "clearstream-nas:pdl-688d265-643902c8" \
    > "$INSTALL/keep-images.txt")
  say "keep-images.txt made ($INSTALL/keep-images.txt)"
fi
do_ install -d -m 700 "$HOME/.local/state/clearstream/keep-images.d"
# Day 37 (the lead: one switch): the automatic fixes for the VPN stack (restart Gluetun, qBittorrent or the engine
# when they're stuck, and qBittorrent's watchdog; docs/SELF-HEALING.md "Day 37: one switch"). One plain question on a
# first install in a terminal, recommended yes; yes writes CLEARSTREAM_HELPER_VPN_FIXES=1 into helper.env (0600, other
# lines kept). Without a terminal and without --vpn-fixes it stays off and says how to turn it on.
LINE='^[[:space:]]*CLEARSTREAM_HELPER_VPN_FIXES[[:space:]]*='  # #554 review 3: as systemd reads it, spaces and all
# On as the helper reads it (systemd strips the spaces and one pair of quotes; the helper wants "1"): the last line wins
fixes_on() {
  [ -f "$ENVF" ] || return 1
  local v
  v=$(grep -E "$LINE" "$ENVF" 2>/dev/null | tail -n 1 | sed -E "s/$LINE//; s/^[[:space:]]+//; s/[[:space:]]+\$//") || return 1
  v=${v#\"}; v=${v%\"}; v=${v#\'}; v=${v%\'}
  [ "$v" = 1 ]
}
if $ASK && $CHECK; then
  say "would ask: $QUESTION"
elif $ASK; then
  printf '%s' "$QUESTION"
  read -r answer || answer=n
  case $answer in [nN]*) FIXES=no ;; *) FIXES=yes ;; esac
fi
if [ -n "$FIXES" ]; then
  if $CHECK; then
    say "would turn the automatic VPN fixes $([ "$FIXES" = yes ] && echo on || echo off) ($ENVF)"
  else
    kept=$(grep -Ev "$LINE" "$ENVF" 2>/dev/null || true)
    (umask 077; { [ -z "$kept" ] || printf '%s\n' "$kept"
      [ "$FIXES" = no ] || echo CLEARSTREAM_HELPER_VPN_FIXES=1; } > "$ENVF.new")
    # #554 review 3: the file keeps its own mode (a new one is 0600)
    if [ -f "$ENVF" ]; then chmod "$(stat -c %a "$ENVF")" "$ENVF.new"; fi
    mv -f "$ENVF.new" "$ENVF"
    [ -s "$ENVF" ] || rm -f "$ENVF"
    say "automatic VPN fixes $([ "$FIXES" = yes ] && echo on || echo off) ($ENVF)"
  fi
elif fixes_on; then
  say "automatic VPN fixes kept on ($ENVF)"
else
  say "automatic VPN fixes are off; to turn them on: $HERE/install.sh --vpn-fixes=yes"
fi
do_ systemctl --user daemon-reload
do_ systemctl --user enable clearstream-helper.service clearstream-watchdog.timer
do_ systemctl --user restart clearstream-helper.service
do_ systemctl --user start clearstream-watchdog.timer
if ! $CHECK; then
  sleep 2
  systemctl --user is-active --quiet clearstream-helper.service || { say "the helper didn't start: journalctl --user -u clearstream-helper"; exit 1; }
  [ -S "$RUNDIR/helper.sock" ] || { say "no socket at $RUNDIR/helper.sock"; exit 1; }
  say "helper running, socket $RUNDIR/helper.sock; watchdog timer: $(systemctl --user is-active clearstream-watchdog.timer)"
fi
cat <<EOF
host-helper install: next, the app's mounts (once): apply the compose hunk in docs/SECURITY.md "Day 30: the host
helper" to ~/.config/clearstream/docker-compose.yml and recreate the app at the deploy. Check after: Settings → Health
shows "Fix it" buttons, and \`journalctl --user -u clearstream-helper\` shows no "refused".
EOF
