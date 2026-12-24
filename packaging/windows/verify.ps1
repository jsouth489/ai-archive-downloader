# Verify Authenticode signatures on one or more files, or every .exe and .dll in a folder.
param([Parameter(Mandatory = $true, ValueFromRemainingArguments = $true)][string[]]$Files)
$ErrorActionPreference = "Stop"
$signtool = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin" -Recurse -Filter signtool.exe |
  Where-Object FullName -like "*x64*" | Select-Object -First 1
if (-not $signtool) { throw "signtool.exe was not found on this machine." }
$targets = @()
foreach ($path in $Files) {
  if (Test-Path $path -PathType Container) {
    $targets += Get-ChildItem $path -Recurse -File | Where-Object { $_.Extension -in ".exe", ".dll" } | ForEach-Object FullName
  } else {
    $targets += $path
  }
}
foreach ($file in $targets) {
  & $signtool.FullName verify /pa /v $file
  if ($LASTEXITCODE -ne 0) { throw "Signature verification failed for $file" }
}
Write-Host "All listed files have a valid Authenticode signature."
