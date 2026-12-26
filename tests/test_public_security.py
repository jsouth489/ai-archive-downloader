"""Public-repo scanning, secret checks, and release signing/provenance."""

from app.config import ROOT

BANNED = ("\u2014", "\u2013")


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _assert_no_dashes(rel: str) -> None:
    text = _read(rel)
    for mark in BANNED:
        assert mark not in text, rel


def test_codeql_workflow_covers_repo_languages_with_least_privilege():
    text = _read(".github/workflows/codeql.yml")
    assert "github/codeql-action/init@" in text
    assert "github/codeql-action/analyze@" in text
    assert "security-extended" in text
    assert "python" in text
    assert "javascript-typescript" in text
    assert "actions" in text
    assert "pull_request:" in text
    assert "branches: [main]" in text
    assert "schedule:" in text
    assert "contents: read" in text
    assert "security-events: write" in text
    assert "permissions:" in text
    _assert_no_dashes(".github/workflows/codeql.yml")


def test_ci_runs_bandit_shellcheck_and_gitleaks():
    ci = _read(".github/workflows/ci.yml")
    assert "bandit" in ci
    assert "shellcheck" in ci
    assert "pip-audit" in ci
    secret = _read(".github/workflows/secret-scan.yml")
    assert "gitleaks" in secret
    assert "pull_request:" in secret
    assert "push:" in secret
    assert "contents: read" in secret
    _assert_no_dashes(".github/workflows/ci.yml")
    _assert_no_dashes(".github/workflows/secret-scan.yml")


def test_dependabot_covers_every_ecosystem_in_the_repo():
    text = _read(".github/dependabot.yml")
    assert "package-ecosystem: github-actions" in text
    assert "package-ecosystem: pip" in text
    assert "package-ecosystem: docker" in text
    _assert_no_dashes(".github/dependabot.yml")


def test_security_md_explains_private_vulnerability_reports():
    text = _read("SECURITY.md")
    assert "vulnerability" in text.lower()
    assert "GitHub" in text
    assert "do not" in text.lower() or "Do not" in text
    _assert_no_dashes("SECURITY.md")


def test_windows_signing_covers_pfx_azure_timestamp_and_verify():
    release = _read(".github/workflows/release.yml")
    sign = _read("packaging/windows/sign.ps1")
    verify = _read("packaging/windows/verify.ps1")
    docs = _read("docs/WINDOWS-SIGNING.md")
    assert "WINDOWS_CERT_PFX" in release and "AZURE_CERT_PROFILE" in release
    assert "azure/artifact-signing-action@v2" in release
    assert "/tr" in sign and "/td SHA256" in sign
    assert "verify /pa" in sign and "verify /pa" in verify
    assert "SignPath" in docs
    assert "signtool verify /pa" in docs
    _assert_no_dashes("docs/WINDOWS-SIGNING.md")
    _assert_no_dashes("packaging/windows/sign.ps1")


def test_macos_signing_notarizes_staples_and_builds_a_dmg():
    script = _read("packaging/macos/sign-and-notarize.sh")
    release = _read(".github/workflows/release.yml")
    docs = _read("docs/MACOS-SIGNING.md")
    assert "codesign --force" in script
    assert "--options runtime" in script
    assert "notarytool submit" in script and "--wait" in script
    assert "stapler staple" in script
    assert "codesign --verify" in script
    assert "spctl --assess" in script
    assert "hdiutil create" in script or "hdiutil create" in release
    assert ".dmg" in release
    assert "MACOS_CERTIFICATE_P12" in release
    assert "spctl --assess" in docs
    _assert_no_dashes("docs/MACOS-SIGNING.md")
    _assert_no_dashes("packaging/macos/sign-and-notarize.sh")


def test_release_always_attests_cosigns_and_checksums():
    text = _read(".github/workflows/release.yml")
    script = _read("packaging/release/cosign-blobs.sh")
    assert "actions/attest-build-provenance@" in text
    assert "sigstore/cosign-installer@" in text
    assert "cosign-blobs.sh" in text
    assert "cosign sign-blob" in script
    assert ".sigstore.json" in script and ".sigstore.json" in text
    assert ".bundle" in script and ".bundle" in text
    assert "SHA256SUMS.txt" in text
    assert "id-token: write" in text
    assert "attestations: write" in text
    assert "HAS_AZURE != 'true' && env.HAS_CERT != 'true'" in text
    assert "HAS_MACOS_CERT != 'true'" in text
    _assert_no_dashes(".github/workflows/release.yml")


def test_release_verification_docs_list_the_public_commands():
    text = _read("docs/VERIFY-RELEASE.md")
    assert "gh attestation verify" in text
    assert "cosign verify-blob" in text
    assert "SHA256SUMS.txt" in text
    assert "WINDOWS_CERT_PFX" in text
    assert "MACOS_CERTIFICATE_P12" in text
    _assert_no_dashes("docs/VERIFY-RELEASE.md")
