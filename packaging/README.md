# Packaging

Install and build instructions (pipx, the Windows installer, Docker, from source, and
signing) are in the main [README](../README.md#install). Windows signing secrets are in
[docs/WINDOWS-SIGNING.md](../docs/WINDOWS-SIGNING.md). macOS signing and notarization
secrets are in [docs/MACOS-SIGNING.md](../docs/MACOS-SIGNING.md).

`windows/` holds the PyInstaller spec and the Inno Setup script that the release workflow
uses. `macos/sign-and-notarize.sh` signs, notarizes and staples the Mac app and DMG.
`release/cosign-blobs.sh` writes the keyless Cosign bundles. How to verify a release is in
[docs/VERIFY-RELEASE.md](../docs/VERIFY-RELEASE.md).
