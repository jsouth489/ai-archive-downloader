# Start the archive manager from a source folder. To install it instead, use the Windows installer
# from the GitHub release, or run: pipx install .   (then: offline-ai-archive). See packaging/README.md.
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
  Write-Host "Python was not found. Install Python 3.11 or newer from https://www.python.org/downloads/ and run this script again."
  exit 1
}
python -m pip install --require-hashes -r requirements.lock
$env:AI_ARCHIVE_OPEN_BROWSER = "1"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8765
