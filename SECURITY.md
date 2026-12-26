# Security

## Supported versions

Security fixes land on the latest release from `main`. Older tags are not patched unless a release note says otherwise.

## Report a vulnerability

Please report security issues privately. Do not open a public GitHub issue, pull request, or discussion for a vulnerability.

1. Open the repository on GitHub.
2. Go to **Security**, then **Report a vulnerability**.
3. Include the affected version, the impact, and steps to reproduce.

If private reporting is not available yet, contact the maintainer through the GitHub account that owns this repository and ask for a private channel. Do not paste exploit details into a public thread.

We will acknowledge the report, investigate, and say when a fix is released.

## What to expect

- Reports about the app, the release installers, the catalog feed, or the GitHub workflows are in scope.
- Issues in third-party models, datasets, or tools listed in the catalog belong with those publishers. Tell us if the catalog points at a compromised download.
- Please give us a reasonable time to fix a confirmed issue before any public write-up.

## Release integrity

Release files are published with `SHA256SUMS.txt`, GitHub artifact attestations, and Sigstore Cosign bundles. Verification steps are in [docs/VERIFY-RELEASE.md](docs/VERIFY-RELEASE.md). Windows and macOS code signing is described in [docs/WINDOWS-SIGNING.md](docs/WINDOWS-SIGNING.md) and [docs/MACOS-SIGNING.md](docs/MACOS-SIGNING.md).
