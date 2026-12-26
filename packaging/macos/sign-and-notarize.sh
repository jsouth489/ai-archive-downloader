#!/bin/bash
# Sign, notarize, staple and verify a macOS .app, and optionally a .dmg.
# Secrets come from the environment, never from git.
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
# Usage:
#   bash packaging/macos/sign-and-notarize.sh path/to/OfflineAIArchive.app [path/to/app.dmg]
#
# Without the certificate secrets the script leaves the app unsigned, still writes
# the DMG when a path is given, and exits 0.
set -euo pipefail

APP="${1:-}"
DMG="${2:-}"
if [ -z "$APP" ] || [ ! -d "$APP" ]; then
  echo "Usage: bash packaging/macos/sign-and-notarize.sh path/to/OfflineAIArchive.app [path/to/app.dmg]" >&2
  exit 2
fi

ROOT="$(cd "$(dirname "$0")" && pwd)"
ENTITLEMENTS="$ROOT/entitlements.plist"

make_dmg() {
  if [ -z "$DMG" ]; then
    return 0
  fi
  rm -f "$DMG"
  hdiutil create -volname "Offline AI Archive" -srcfolder "$APP" -ov -format UDZO "$DMG"
}

if [ -z "${MACOS_CERTIFICATE_P12:-}" ] || [ -z "${MACOS_CERTIFICATE_PASSWORD:-}" ] || [ -z "${MACOS_SIGNING_IDENTITY:-}" ]; then
  echo "No macOS signing secrets are set, so $APP stays unsigned. See docs/MACOS-SIGNING.md."
  make_dmg
  exit 0
fi

if [ -z "${APPLE_API_KEY:-}${APPLE_API_KEY_ID:-}${APPLE_API_ISSUER:-}" ] && [ -z "${APPLE_ID:-}${APPLE_TEAM_ID:-}${APPLE_APP_PASSWORD:-}" ]; then
  echo "macOS signing secrets are set, but notarization secrets are missing. See docs/MACOS-SIGNING.md." >&2
  exit 1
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

sign_path() {
  codesign --force --deep --options runtime --timestamp --entitlements "$ENTITLEMENTS" \
    --sign "$MACOS_SIGNING_IDENTITY" "$1"
}

verify_app() {
  codesign --verify --deep --strict --verbose=2 "$APP"
  spctl --assess --type execute --verbose=2 "$APP"
}

verify_dmg() {
  codesign --verify --verbose=2 "$DMG"
  spctl --assess --type open --context context:primary-signature --verbose=2 "$DMG"
}

notarize() {
  local target="$1"
  if [ -n "${APPLE_API_KEY:-}" ] && [ -n "${APPLE_API_KEY_ID:-}" ] && [ -n "${APPLE_API_ISSUER:-}" ]; then
    KEYFILE="${RUNNER_TEMP:-/tmp}/AuthKey_${APPLE_API_KEY_ID}.p8"
    printf '%s\n' "$APPLE_API_KEY" > "$KEYFILE"
    xcrun notarytool submit "$target" --key "$KEYFILE" --key-id "$APPLE_API_KEY_ID" --issuer "$APPLE_API_ISSUER" --wait
    rm -f "$KEYFILE"
    return
  fi
  xcrun notarytool submit "$target" --apple-id "$APPLE_ID" --team-id "$APPLE_TEAM_ID" --password "$APPLE_APP_PASSWORD" --wait
}

sign_path "$APP"
codesign --verify --deep --strict --verbose=2 "$APP"

ZIP="${APP%.app}.zip"
rm -f "$ZIP"
ditto -c -k --keepParent "$APP" "$ZIP"
notarize "$ZIP"
xcrun stapler staple "$APP"
verify_app

make_dmg
if [ -n "$DMG" ]; then
  codesign --force --timestamp --sign "$MACOS_SIGNING_IDENTITY" "$DMG"
  notarize "$DMG"
  xcrun stapler staple "$DMG"
  verify_dmg
fi

echo "macOS signing finished for $APP"
