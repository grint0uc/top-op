#!/usr/bin/env bash
# Notarize and staple a signed .dmg (run sign_macos.sh on the .app and the .dmg first).
#   APPLE_ID            Apple ID email of the developer account
#   APPLE_TEAM_ID       10-character team id
#   APPLE_APP_PASSWORD  app-specific password for that Apple ID (appleid.apple.com)
# usage: packaging/notarize_macos.sh dist/desktop/top-op-*.dmg
set -euo pipefail
dmg=${1:?usage: notarize_macos.sh <file.dmg>}
: "${APPLE_ID:?}" "${APPLE_TEAM_ID:?}" "${APPLE_APP_PASSWORD:?}"
xcrun notarytool submit "$dmg" --apple-id "$APPLE_ID" --team-id "$APPLE_TEAM_ID" \
  --password "$APPLE_APP_PASSWORD" --wait --timeout 30m
xcrun stapler staple "$dmg"
xcrun stapler validate "$dmg"
spctl --assess --type open --context context:primary-signature --verbose=2 "$dmg" || true
