#!/usr/bin/env bash
# Sign top-op.app (inside-out, hardened runtime) or a .dmg with a Developer ID Application
# certificate. CI runs it only when the APPLE_* secrets exist; locally, set them yourself.
#   APPLE_DEVELOPER_ID_P12       base64 of the exported .p12 (certificate + private key)
#   APPLE_DEVELOPER_ID_PASSWORD  its export password
# usage: packaging/sign_macos.sh dist/desktop/top-op.app | dist/desktop/top-op-*.dmg
set -euo pipefail
target=${1:?usage: sign_macos.sh <top-op.app|file.dmg>}
here=$(cd "$(dirname "$0")" && pwd)
entitlements="$here/entitlements.plist"
tmp=${RUNNER_TEMP:-${TMPDIR:-/tmp}}
keychain="$tmp/topop-signing.keychain-db"
identity_file="$tmp/topop-signing.identity"

if [ ! -f "$identity_file" ]; then
  : "${APPLE_DEVELOPER_ID_P12:?APPLE_DEVELOPER_ID_P12 is not set}"
  : "${APPLE_DEVELOPER_ID_PASSWORD:?APPLE_DEVELOPER_ID_PASSWORD is not set}"
  kc_pass=$(openssl rand -hex 16)
  printf '%s' "$APPLE_DEVELOPER_ID_P12" | base64 --decode > "$tmp/topop-cert.p12"
  security create-keychain -p "$kc_pass" "$keychain"
  security set-keychain-settings -lut 21600 "$keychain"
  security unlock-keychain -p "$kc_pass" "$keychain"
  security import "$tmp/topop-cert.p12" -k "$keychain" -P "$APPLE_DEVELOPER_ID_PASSWORD" \
    -T /usr/bin/codesign
  rm -f "$tmp/topop-cert.p12"
  security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$kc_pass" "$keychain" >/dev/null
  # shellcheck disable=SC2046
  security list-keychains -d user -s "$keychain" $(security list-keychains -d user | tr -d '"')
  security find-identity -v -p codesigning "$keychain" \
    | awk -F'"' '/Developer ID Application/ { print $2; exit }' > "$identity_file"
  [ -s "$identity_file" ] || { echo "no 'Developer ID Application' identity in the .p12" >&2; exit 1; }
fi
identity=$(cat "$identity_file")
sign() { codesign --force --timestamp --options runtime --entitlements "$entitlements" --sign "$identity" "$@"; }

case "$target" in
  *.app)
    # every Mach-O file first (libraries, extension modules, the executable), then the bundle
    find "$target/Contents" -type f -print0 \
      | xargs -0 file --mime-type -F $'\t' \
      | awk -F'\t' '$2 ~ /x-mach-binary/ { print $1 }' \
      | while IFS= read -r f; do sign "$f"; done
    sign "$target"
    codesign --verify --deep --strict --verbose=2 "$target"
    ;;
  *.dmg)
    codesign --force --timestamp --sign "$identity" "$target"
    codesign --verify --verbose=2 "$target"
    ;;
  *) echo "unsupported target: $target" >&2; exit 2 ;;
esac
echo "signed $target as: $identity"
