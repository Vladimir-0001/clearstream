#!/usr/bin/env bash
# Install or update Clearstream's host helper and its first watchdog (docs/OPERATIONS.md "Health page: the host
# helper"). A deploy step for the desk or the lead, after the PR that carries it is merged (rules card, Never 4).
#
#   deployment/host-helper/install.sh            # install or update, start both
#   deployment/host-helper/install.sh --check    # say what it would do; change nothing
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
[ "${1:-}" = --check ] && CHECK=true

say() { echo "host-helper install: $*"; }
do_() { if $CHECK; then say "would run: $*"; else "$@"; fi; }

[ "$(id -u)" -ne 0 ] || { say "run as the owner's account, not root"; exit 1; }
id -nG | tr ' ' '\n' | grep -qx docker || { say "this account is not in the docker group"; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { say "needs python3 3.10 or newer"; exit 1; }
python3 -I -m py_compile "$HERE/clearstream_helper.py"
# The rules are checked before anything is installed: a bad rules file would run no rule at all.
python3 -I -c 'import importlib.util as u, sys; s = u.spec_from_file_location("h", sys.argv[1]); m = u.module_from_spec(s)
s.loader.exec_module(m); m.load_rules(m.Path(sys.argv[2])); print("host-helper install: rules ok")' \
  "$HERE/clearstream_helper.py" "$HERE/rules.json"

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
