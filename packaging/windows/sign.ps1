# Sign one or more files, or every .exe and .dll in a folder, with a code-signing certificate.
#
# PFX path (repository secrets or local env):
#   WINDOWS_CERT_PFX       the .pfx file, base64 encoded
#   WINDOWS_CERT_PASSWORD  its password
#
# Azure Artifact Signing is handled by the release workflow through
# azure/artifact-signing-action, not by this script. See docs/WINDOWS-SIGNING.md.
#
# Used by .github/workflows/release.yml. The certificate never touches the repository.
param([Parameter(Mandatory = $true, ValueFromRemainingArguments = $true)][string[]]$Files)
$ErrorActionPreference = "Stop"
if (-not $env:WINDOWS_CERT_PFX -or -not $env:WINDOWS_CERT_PASSWORD) {
  Write-Host "No PFX signing certificate is set up, so the files stay unsigned."
  exit 0
}

function Expand-SignTargets([string[]]$Paths) {
  $out = @()
  foreach ($path in $Paths) {
    if (Test-Path $path -PathType Container) {
      $out += Get-ChildItem $path -Recurse -File | Where-Object { $_.Extension -in ".exe", ".dll" } | ForEach-Object FullName
    } else {
      $out += $path
    }
  }
  return $out
}

$targets = Expand-SignTargets $Files
if (-not $targets) { throw "Nothing to sign." }
$pfx = Join-Path $(if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { $env:TEMP }) "signing-cert.pfx"
try {
  [IO.File]::WriteAllBytes($pfx, [Convert]::FromBase64String($env:WINDOWS_CERT_PFX))
  $signtool = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin" -Recurse -Filter signtool.exe |
    Where-Object FullName -like "*x64*" | Select-Object -First 1
  if (-not $signtool) { throw "signtool.exe was not found on this runner." }
  foreach ($file in $targets) {
    & $signtool.FullName sign /f $pfx /p $env:WINDOWS_CERT_PASSWORD /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 $file
    if ($LASTEXITCODE -ne 0) { throw "Signing failed for $file" }
    & $signtool.FullName verify /pa /v $file
    if ($LASTEXITCODE -ne 0) { throw "Signature verification failed for $file" }
  }
} finally {
  if (Test-Path $pfx) { Remove-Item $pfx -Force }
}
