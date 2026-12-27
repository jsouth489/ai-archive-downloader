# macOS signing and notarization

Until the Mac app is signed and notarized, Gatekeeper warns that the developer cannot be verified. The release workflow signs the `.app` and the `.dmg`, notarizes both, and staples both when the matching repository secrets are set. Without those secrets the same workflow still publishes an unsigned app zip and DMG, and still writes checksums, GitHub attestations and Cosign signatures. See [VERIFY-RELEASE.md](VERIFY-RELEASE.md).

The usual Mac setup is still `install-macos.sh`, which installs the app and makes its entry in `~/Applications` on that computer. The release zip and DMG carry a bundle whose launcher looks for Python 3.11 or newer, installs the wheel inside the bundle, and starts the menu bar app.

Signing never runs on a pull request from a fork, and the certificate or Apple password never goes into the repository.

## What you need from Apple

1. An Apple Developer Program membership.
2. A Developer ID Application certificate, exported as a `.p12` that includes the private key.
3. Either an App Store Connect API key, or an Apple ID with an app-specific password.

## Add the secrets

In the GitHub repository: Settings, Secrets and variables, Actions, New repository secret.

### Certificate

1. Export the Developer ID Application certificate as a `.p12`.
2. Base64-encode the file. On macOS: `base64 -i cert.p12 | tr -d '\n'`.
3. Save that string as `MACOS_CERTIFICATE_P12`.
4. Save the `.p12` password as `MACOS_CERTIFICATE_PASSWORD`.
5. Save the identity string as `MACOS_SIGNING_IDENTITY`, for example `Developer ID Application: Your Name (TEAMID)`.

### Notarization with an API key (preferred)

1. In App Store Connect, create an API key with Developer access.
2. Save the `.p8` file contents as `APPLE_API_KEY`.
3. Save the key id as `APPLE_API_KEY_ID`.
4. Save the issuer id as `APPLE_API_ISSUER`.

### Notarization with an Apple ID

1. Create an app-specific password for the Apple ID.
2. Save `APPLE_ID`, `APPLE_TEAM_ID` and `APPLE_APP_PASSWORD`.

If both the API key secrets and the Apple ID secrets are set, the script uses the API key.

When the certificate secrets are set, notarization secrets are required. The release job fails rather than shipping a signed but un-notarized Mac build.

## What the release job does

`packaging/macos/sign-and-notarize.sh`:

1. Signs the app with the hardened runtime (`codesign --options runtime`) and the entitlements in `packaging/macos/entitlements.plist`.
2. Submits the app to Apple with `xcrun notarytool submit --wait`.
3. Staples the ticket with `xcrun stapler staple`.
4. Checks the app with `codesign --verify --deep --strict` and `spctl --assess --type execute`.
5. Builds `OfflineAIArchive-macos-<version>.dmg`, signs it, notarizes it, staples it, then checks it with `codesign --verify` and `spctl --assess --type open --context context:primary-signature`.

## Confirm a release is signed

1. Push a version tag such as `v9.0.2`, or run the Release workflow by hand.
2. Open the macOS job log. You should see either the sign and notarize steps, or a note that the app stays unsigned.
3. Download `OfflineAIArchive-macos-<version>.zip` and `OfflineAIArchive-macos-<version>.dmg`.
4. On a Mac: `codesign --verify --deep --strict --verbose=2 OfflineAIArchive.app` and `spctl --assess --type execute -vv OfflineAIArchive.app`.
5. `stapler validate OfflineAIArchive.app` and `stapler validate OfflineAIArchive-macos-<version>.dmg` should succeed after notarization.
6. Also check the keyless signatures in [VERIFY-RELEASE.md](VERIFY-RELEASE.md). Those work even when the Mac build is still unsigned.

## Local signing

From a Mac with Xcode command line tools:

```
export MACOS_CERTIFICATE_P12="<base64 p12>"
export MACOS_CERTIFICATE_PASSWORD="<password>"
export MACOS_SIGNING_IDENTITY="Developer ID Application: Your Name (TEAMID)"
export APPLE_API_KEY="$(cat AuthKey_XXXX.p8)"
export APPLE_API_KEY_ID="XXXX"
export APPLE_API_ISSUER="<issuer uuid>"
bash packaging/macos/sign-and-notarize.sh dist/OfflineAIArchive.app dist/OfflineAIArchive-macos.dmg
```

Leave those variables unset to keep a local build unsigned.
