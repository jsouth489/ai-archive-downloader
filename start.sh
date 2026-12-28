#!/usr/bin/env sh
# Start the archive manager on macOS or Linux from a source folder. Windows users can run start.bat.
# To install it as a command instead: pipx install . (then run offline-ai-archive). See packaging/README.md.
set -eu
cd "$(dirname "$0")"

# macOS ships an older python3 (3.9) with the command line tools, so look for a new enough one by name first.
# Set AI_ARCHIVE_PYTHON to pick a specific interpreter.
ok_python() {
  "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1
}
PY=""
for candidate in ${AI_ARCHIVE_PYTHON:-} python3.13 python3.12 python3.11 python3; do
  if command -v "$candidate" >/dev/null 2>&1 && ok_python "$candidate"; then
    PY="$candidate"
    break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.11 or newer was not found."
  echo "macOS: brew install python@3.13, or get the installer from python.org."
  echo "Linux: install python3.11 or newer and its venv package, such as sudo apt install python3 python3-venv."
  exit 1
fi

# A .venv made by an older Python cannot run the app, so make a fresh one.
if [ -d .venv ] && ! ok_python .venv/bin/python; then
  echo "The .venv folder uses an older Python. Making a new one with $PY."
  rm -rf ./.venv
fi
if [ ! -d .venv ]; then
  if ! "$PY" -m venv .venv; then
    echo "Could not make the .venv folder. On Debian or Ubuntu, install the venv package: sudo apt install python3-venv"
    exit 1
  fi
fi
. .venv/bin/activate
python -m pip install --require-hashes -r requirements.lock
export AI_ARCHIVE_OPEN_BROWSER="${AI_ARCHIVE_OPEN_BROWSER:-1}"
if [ "$AI_ARCHIVE_OPEN_BROWSER" = "0" ]; then
  exec python -m app --no-window --port "${AI_ARCHIVE_PORT:-8765}"
fi
exec python -m app --port "${AI_ARCHIVE_PORT:-8765}"
