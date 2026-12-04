#!/usr/bin/env bash
# The undo of install.sh (docs/OPERATIONS.md "Health page: the host helper"): stops and removes the helper and the
# watchdog. The Health page then reads "Fix it needs the host helper" and stays read-only; nothing else changes.
#
#   deployment/host-helper/uninstall.sh            # stop and remove the units and the installed script
#   deployment/host-helper/uninstall.sh --purge    # also the token and the event log (the app's mount then points at
#                                                  # an empty folder; take the compose hunk out at the next deploy)
set -euo pipefail
UNITS=$HOME/.config/systemd/user
say() { echo "host-helper uninstall: $*"; }
systemctl --user disable --now clearstream-watchdog.timer clearstream-helper.service 2>/dev/null || true
systemctl --user stop clearstream-watchdog.service 2>/dev/null || true
rm -f "$UNITS/clearstream-helper.service" "$UNITS/clearstream-watchdog.service" "$UNITS/clearstream-watchdog.timer"
systemctl --user daemon-reload
rm -rf "$HOME/.config/clearstream/host-helper"
rm -f "$HOME/.local/state/clearstream/helper-run/helper.sock"
if [ "${1:-}" = --purge ]; then
  rm -f "$HOME/.config/clearstream/secrets/helper-token"
  rm -rf "$HOME/.local/state/clearstream/host-helper"
  say "token and event log removed"
fi
say "helper and watchdog removed (the cloudflared unit itself is untouched)"
