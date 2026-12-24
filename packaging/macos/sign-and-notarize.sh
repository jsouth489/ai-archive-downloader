#!/bin/bash
# Sign, notarize and staple a macOS .app. Secrets come from the environment, never from git.
#
# Required to sign:
#   MACOS_CERTIFICATE_P12       base64 of the Developer ID Application .p12
#   MACOS_CERTIFICATE_PASSWORD  password for that .p12
#   MACOS_SIGNING_IDENTITY      for example: Developer ID Application: Your Name (TEAMID)
#
# Required to notarize (pick one path):
#   APPLE_API_KEY, APPLE_API_KEY_ID, APPLE_API_ISSUER
#   or APPLE_ID, APPLE_TEAM_ID, APPLE_APP_PASSWORD
#
# Without the certificate secrets the script leaves the app unsigned and exits 0.
set -euo pipefail

APP="${1:-}"
if [ -z "$APP" ] || [ ! -d "$APP" ]; then
  echo "Usage: bash packaging/macos/sign-and-notarize.sh path/to/OfflineAIArchive.app" >&2
  exit 2
fi

ROOT="$(cd "$(dirname "$0")" && pwd)"
ENTITLEMENTS="$ROOT/entitlements.plist"

if [ -z "${MACOS_CERTIFICATE_P12:-}" ] || [ -z "${MACOS_CERTIFICATE_PASSWORD:-}" ] || [ -z "${MACOS_SIGNING_IDENTITY:-}" ]; then
  echo "No macOS signing secrets are set, so $APP stays unsigned. See docs/MACOS-SIGNING.md."
  exit 0
fi

KEYCHAIN="${RUNNER_TEMP:-/tmp}/offline-ai-archive-signing.keychain-db"
P12="${RUNNER_TEMP:-/tmp}/macos-cert.p12"
cleanup() {
  rm -f "$P12"
  security delete-keychain "$KEYCHAIN" >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "$MACOS_CERTIFICATE_P12" | base64 --decode > "$P12"
security create-keychain -p "${KEYCHAIN_PASSWORD:-ci-temp}" "$KEYCHAIN"
security set-keychain-settings -lut 21600 "$KEYCHAIN"
security unlock-keychain -p "${KEYCHAIN_PASSWORD:-ci-temp}" "$KEYCHAIN"
security import "$P12" -k "$KEYCHAIN" -P "$MACOS_CERTIFICATE_PASSWORD" -T /usr/bin/codesign -T /usr/bin/security
security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "${KEYCHAIN_PASSWORD:-ci-temp}" "$KEYCHAIN"
security list-keychains -d user -s "$KEYCHAIN" login.keychain

codesign --force --deep --options runtime --timestamp --entitlements "$ENTITLEMENTS" \
  --sign "$MACOS_SIGNING_IDENTITY" "$APP"
codesign --verify --deep --strict --verbose=2 "$APP"

ZIP="${APP%.app}.zip"
rm -f "$ZIP"
ditto -c -k --keepParent "$APP" "$ZIP"

notarize() {
  if [ -n "${APPLE_API_KEY:-}" ] && [ -n "${APPLE_API_KEY_ID:-}" ] && [ -n "${APPLE_API_ISSUER:-}" ]; then
    KEYFILE="${RUNNER_TEMP:-/tmp}/AuthKey_${APPLE_API_KEY_ID}.p8"
    printf '%s\n' "$APPLE_API_KEY" > "$KEYFILE"
    xcrun notarytool submit "$ZIP" --key "$KEYFILE" --key-id "$APPLE_API_KEY_ID" --issuer "$APPLE_API_ISSUER" --wait
    rm -f "$KEYFILE"
    return
  fi
  if [ -n "${APPLE_ID:-}" ] && [ -n "${APPLE_TEAM_ID:-}" ] && [ -n "${APPLE_APP_PASSWORD:-}" ]; then
    xcrun notarytool submit "$ZIP" --apple-id "$APPLE_ID" --team-id "$APPLE_TEAM_ID" --password "$APPLE_APP_PASSWORD" --wait
    return
  fi
  echo "Signed, but notarization secrets are missing. See docs/MACOS-SIGNING.md."
  return 0
}

notarize
xcrun stapler staple "$APP" || echo "Staple skipped because notarization did not finish."
echo "macOS signing finished for $APP"
