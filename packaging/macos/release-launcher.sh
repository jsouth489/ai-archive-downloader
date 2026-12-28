#!/bin/bash
# Starts Offline AI Archive from the release app bundle.
# The Mac's own python3 is too old, so this looks for Python 3.11 or newer,
# installs the wheel inside the bundle into a private virtual environment,
# and starts the menu bar app. Failures are written to the log and shown on screen.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WHEEL="$(ls "$ROOT/Resources/"offline_ai_archive-*.whl 2>/dev/null | head -n 1 || true)"
DATA="$HOME/Library/Application Support/Offline AI Archive"
VENV="$DATA/release-venv"
LOG="$HOME/Library/Logs/Offline AI Archive.log"
STAMP="$VENV/wheel-name"

mkdir -p "$DATA" "$(dirname "$LOG")"

alert() {
  /usr/bin/osascript -e "display alert \"Offline AI Archive\" message \"$1\"" >/dev/null 2>&1 || true
}

fail() {
  echo "$1" >> "$LOG"
  alert "$1"
  exit 1
}

ok_python() {
  "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1
}

find_python() {
  local candidate
  for candidate in \
    /opt/homebrew/bin/python3.13 /usr/local/bin/python3.13 \
    /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 \
    /opt/homebrew/bin/python3.11 /usr/local/bin/python3.11 \
    python3.13 python3.12 python3.11 python3; do
    if [ -x "$candidate" ] || command -v "$candidate" >/dev/null 2>&1; then
      if ok_python "$candidate"; then
        printf '%s\n' "$candidate"
        return 0
      fi
    fi
  done
  return 1
}

[ -n "$WHEEL" ] && [ -f "$WHEEL" ] || fail "The app bundle is missing its wheel. Download the release again, or run install-macos.sh."

PY="$(find_python)" || fail "Python 3.11 or newer was not found. Run install-macos.sh from the GitHub release, or install Python with Homebrew: brew install python@3.13"

if [ ! -x "$VENV/bin/python" ] || [ "$(cat "$STAMP" 2>/dev/null || true)" != "$(basename "$WHEEL")" ]; then
  rm -rf "$VENV"
  "$PY" -m venv "$VENV" >> "$LOG" 2>&1 || fail "Could not make a Python environment for Offline AI Archive. See $LOG"
  "$VENV/bin/python" -m pip install --upgrade pip >> "$LOG" 2>&1 || true
  "$VENV/bin/python" -m pip install "$WHEEL" >> "$LOG" 2>&1 || fail "Could not install Offline AI Archive from the app bundle. See $LOG"
  "$VENV/bin/python" -m pip install "pywebview>=5.0" "pystray>=0.19,<1" "Pillow>=10,<13" >> "$LOG" 2>&1 || true
  basename "$WHEEL" > "$STAMP"
fi

export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
exec "$VENV/bin/offline-ai-archive" >> "$LOG" 2>&1
