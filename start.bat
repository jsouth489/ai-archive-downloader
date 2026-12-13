@echo off
rem Start the archive manager from a source folder. To install it instead, use the Windows installer
rem from the GitHub release, or run: pipx install .   (then: offline-ai-archive). See packaging\README.md.
setlocal
cd /d "%~dp0"
where python >nul 2>&1
if errorlevel 1 (
  echo Python was not found. Install Python 3.11 or newer from https://www.python.org/downloads/ and run this file again.
  pause
  exit /b 1
)
python -m pip install --require-hashes -r requirements.lock
if errorlevel 1 (
  echo Could not install Python packages.
  pause
  exit /b 1
)
set AI_ARCHIVE_OPEN_BROWSER=1
python -m uvicorn app.main:app --host 127.0.0.1 --port 8765
if errorlevel 1 pause
