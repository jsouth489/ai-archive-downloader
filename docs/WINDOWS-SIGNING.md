# Windows code signing

Until the Windows build is signed, SmartScreen warns that the publisher is unknown. The release workflow signs the app and the installer when the matching repository secrets are set. Without those secrets the same workflow still publishes unsigned Windows binaries, and still writes checksums, GitHub attestations and Cosign signatures. See [VERIFY-RELEASE.md](VERIFY-RELEASE.md).

Signing never runs on a pull request from a fork, and the certificate or client secret never goes into the repository.

## Pick a signing path

| Path | When to use it | Secrets |
| --- | --- | --- |
| PFX certificate | You already have a code-signing `.pfx` whose private key can sit in GitHub Actions | `WINDOWS_CERT_PFX`, `WINDOWS_CERT_PASSWORD` |
| Azure Artifact Signing | You want a cloud signing account (the current name for Azure Trusted Signing). This is the usual path for an EV certificate or a hardware-backed key | `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET`, `AZURE_SIGNING_ENDPOINT`, `AZURE_SIGNING_ACCOUNT`, `AZURE_CERT_PROFILE` |
| SignPath Foundation | Free Authenticode signing for qualifying open source projects | SignPath project secrets, after SignPath approves the project |
| Unsigned | No secrets yet | none |

If both Azure Artifact Signing secrets and PFX secrets are set, the workflow uses Azure Artifact Signing.

## Add the secrets

In the GitHub repository: Settings, Secrets and variables, Actions, New repository secret.

### PFX

1. Export the code-signing certificate as a `.pfx` that includes the private key.
2. Base64-encode the file. On Windows PowerShell: `[Convert]::ToBase64String([IO.File]::ReadAllBytes("cert.pfx"))`. On macOS or Linux: `base64 -w 0 cert.pfx`.
3. Save that string as `WINDOWS_CERT_PFX`.
4. Save the `.pfx` password as `WINDOWS_CERT_PASSWORD`.

The Windows release job writes the `.pfx` to the runner temp folder, signs every `.exe` and `.dll` in the app folder plus the installer, timestamps with RFC 3161, verifies each signature with `signtool verify /pa`, then deletes the `.pfx`. `packaging/windows/sign.ps1` signs. `packaging/windows/verify.ps1` checks.

### Azure Artifact Signing (Trusted Signing)

1. Create an Artifact Signing account, complete identity validation, and create a certificate profile. Note the account endpoint for the region you chose, the account name, and the profile name.
2. Create an app registration. Give it the Artifact Signing Certificate Profile Signer role on that profile.
3. Create a client secret for the app registration.
4. Save these repository secrets:
   - `AZURE_TENANT_ID`: the Directory (tenant) ID
   - `AZURE_CLIENT_ID`: the Application (client) ID
   - `AZURE_CLIENT_SECRET`: the client secret value
   - `AZURE_SIGNING_ENDPOINT`: the account endpoint, for example `https://wus2.codesigning.azure.net`
   - `AZURE_SIGNING_ACCOUNT`: the Artifact Signing account name
   - `AZURE_CERT_PROFILE`: the certificate profile name

The workflow calls `azure/artifact-signing-action` only when every Azure secret above is present.

### SignPath Foundation (free OSS option)

[SignPath Foundation](https://signpath.org/) offers free code signing for qualifying open source projects. Apply with this repository, wait for approval, then follow SignPath's GitHub Actions guide for Authenticode. Keep the SignPath API token in repository secrets. Do not commit it. After SignPath is wired, still verify with `signtool verify /pa`. Until then, PFX or Azure Artifact Signing are the paths this workflow already runs.

## EV certificate on a hardware token

An EV certificate whose private key lives on a USB token cannot be copied into `WINDOWS_CERT_PFX`. Use Azure Artifact Signing, or another cloud signing service that exposes the key to `signtool`, then put that service's credentials in the Azure secrets (or extend `sign.ps1` for that vendor). After the first signed release, SmartScreen reputation still builds over downloads, but the publisher name is present from the first signed build.

## Confirm a release is signed

1. Push a version tag such as `v9.0.2`, or run the Release workflow by hand.
2. Open the Windows job log. You should see either the PFX sign step, the Azure Artifact Signing step, or a note that the build stays unsigned.
3. Download `OfflineAIArchive-Setup-<version>.exe`.
4. On Windows: `signtool verify /pa /v OfflineAIArchive-Setup-<version>.exe`. The output should list the publisher and a timestamp.
5. Install it. SmartScreen should show the publisher name from the certificate.
6. Also check the keyless signatures in [VERIFY-RELEASE.md](VERIFY-RELEASE.md). Those work even when the Windows build is still unsigned.

## Local signing

From a Windows machine with the Windows SDK:

```
$env:WINDOWS_CERT_PFX = "<base64 pfx>"
$env:WINDOWS_CERT_PASSWORD = "<password>"
pwsh packaging/windows/sign.ps1 dist\OfflineAIArchive
pwsh packaging/windows/verify.ps1 dist\OfflineAIArchive
```

Leave those variables unset to keep a local build unsigned.
