#!/usr/bin/env sh
# Start the archive manager on macOS or Linux. Windows users can run start.bat.
set -eu
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1; then
  echo "Python 3.11 or newer was not found. Install it, then run this script again."
  exit 1
fi
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
. .venv/bin/activate
python -m pip install --require-hashes -r requirements.lock
export AI_ARCHIVE_OPEN_BROWSER="${AI_ARCHIVE_OPEN_BROWSER:-1}"
exec python -m uvicorn app.main:app --host 127.0.0.1 --port "${AI_ARCHIVE_PORT:-8765}"
