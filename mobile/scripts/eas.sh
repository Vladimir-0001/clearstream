#!/bin/sh
# Every EAS command for the iPhone app goes through here (README "TestFlight"). Plain `eas build` inside this Git
# repository uploads the whole repository to Expo's build servers, docs and notes included, because EAS archives from
# the Git root. Without version control and rooted at this folder, it uploads only the app (minus .gitignore's
# node_modules, .expo, dist and signing files).
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
cd "$here"
export EAS_NO_VCS=1 EAS_PROJECT_ROOT="$here"
# Expo Go stays the quick check loop (clearview-expo.service); the TestFlight build is the family's app.
export EAS_BUILD_NO_EXPO_GO_WARNING=true
# The App Store Connect API key's IDs and the path of its .p8 (0600, outside every checkout), when the lead has
# collected one: EXPO_ASC_API_KEY_PATH, EXPO_ASC_KEY_ID, EXPO_ASC_ISSUER_ID, EXPO_APPLE_TEAM_ID, EXPO_APPLE_TEAM_TYPE.
# Without it, EAS asks for an Apple ID sign-in in the terminal instead.
asc="${CLEARSTREAM_ASC_ENV:-$HOME/.config/clearstream-ios/asc.env}"
if [ -f "$asc" ]; then
  set -a
  . "$asc"
  set +a
fi
exec npx -y eas-cli@27.11.0 "$@"
