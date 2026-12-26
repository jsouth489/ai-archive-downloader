# Verify a release

Every GitHub release publishes the installers, `SHA256SUMS.txt`, and a Cosign bundle for each file. GitHub also stores a build provenance attestation for each artifact. These checks work as soon as this workflow is on `main`. Windows Authenticode and Apple notarization start after the matching certificates are added.

Replace `<version>` with the release version, for example `9.1.0`. Run the commands in the folder that holds the downloaded files.

## Checksums

```
sha256sum -c SHA256SUMS.txt
```

On macOS, `shasum -a 256 -c SHA256SUMS.txt` does the same check.

## GitHub artifact attestation

```
gh attestation verify OfflineAIArchive-Setup-<version>.exe --repo jsouth489/ai-archive-downloader
gh attestation verify offline_ai_archive-<version>-py3-none-any.whl --repo jsouth489/ai-archive-downloader
gh attestation verify OfflineAIArchive-macos-<version>.dmg --repo jsouth489/ai-archive-downloader
```

Use the same command for the portable zip, the Mac zip, the source tarball, `install-macos.sh`, and `SHA256SUMS.txt`.

## Cosign keyless signature

Each release file has `<file>.sigstore.json` and a matching `<file>.bundle`. Either bundle works.

```
cosign verify-blob OfflineAIArchive-Setup-<version>.exe \
  --bundle OfflineAIArchive-Setup-<version>.exe.sigstore.json \
  --certificate-identity-regexp "https://github.com/jsouth489/ai-archive-downloader/.github/workflows/release.yml@.*" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com"
```

The container image is signed by digest after it is pushed to `ghcr.io/jsouth489/ai-archive-downloader`.

## Windows and macOS signatures

After a Windows certificate is in place:

```
signtool verify /pa /v OfflineAIArchive-Setup-<version>.exe
```

After Apple signing and notarization are in place:

```
codesign --verify --deep --strict --verbose=2 OfflineAIArchive.app
spctl --assess --type execute -vv OfflineAIArchive.app
stapler validate OfflineAIArchive.app
```

## Secrets Joe adds when the certificates are ready

These are optional. Keyless attestations, Cosign signatures and checksums do not need them.

Windows PFX: `WINDOWS_CERT_PFX`, `WINDOWS_CERT_PASSWORD`.

Windows Azure Artifact Signing: `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET`, `AZURE_SIGNING_ENDPOINT`, `AZURE_SIGNING_ACCOUNT`, `AZURE_CERT_PROFILE`.

macOS: `MACOS_CERTIFICATE_P12`, `MACOS_CERTIFICATE_PASSWORD`, `MACOS_SIGNING_IDENTITY`, plus either `APPLE_API_KEY`, `APPLE_API_KEY_ID` and `APPLE_API_ISSUER`, or `APPLE_ID`, `APPLE_TEAM_ID` and `APPLE_APP_PASSWORD`.

Setup steps are in [WINDOWS-SIGNING.md](WINDOWS-SIGNING.md) and [MACOS-SIGNING.md](MACOS-SIGNING.md).
