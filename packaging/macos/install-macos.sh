#!/bin/bash
# Installs Offline AI Archive on a Mac in one go:
#   1. Homebrew, if it is missing (asks first)
#   2. Python 3.13, pipx and the download tools: git, git-lfs, aria2, par2
#   3. The app itself, with pipx, plus the Hugging Face downloader and the menu bar icon
#   4. "Offline AI Archive" in ~/Applications, so it opens from Launchpad, Spotlight or Finder
#
# Usage:
#   bash install-macos.sh                    use the .whl from the release beside this script or in Downloads
#   bash install-macos.sh --wheel FILE.whl   use this wheel (a .whl.zip from a browser is fine too)
#   bash packaging/macos/install-macos.sh    from a source folder, installs that folder
# Options: --yes (no questions), --no-open (do not open the app at the end),
#          --no-app (skip the Applications entry), --uninstall, --help
#
# It never runs sudo itself. Homebrew's own installer may ask for your Mac password.
# Written for the bash 3.2 that ships with macOS.

set -euo pipefail

APP_NAME="Offline AI Archive"
PACKAGE="offline-ai-archive"
PYTHON_FORMULA="python@3.13"
BREW_FORMULAS="python@3.13 pipx git git-lfs aria2 par2"
# Keep these in step with HF_PACKAGES in app/prereqs.py and the tray note in the README.
EXTRA_PACKAGES=("huggingface_hub[cli]>=2.7,<3" "hf_xet>=1.8,<2" "pystray>=0.19,<1" "Pillow>=10,<13")
APP_DIR="$HOME/Applications/$APP_NAME.app"
LOG_FILE="$HOME/Library/Logs/$APP_NAME.log"
BREW_INSTALL_URL="https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh"

ASSUME_YES=0
OPEN_AT_END=1
MAKE_APP=1
UNINSTALL=0
WHEEL=""

say() { printf '\n==> %s\n' "$*"; }
note() { printf '    %s\n' "$*"; }
fail() { printf '\nStopped: %s\n' "$*" >&2; exit 1; }

usage() {
  sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'
}

# Ask a yes or no question. Reads the keyboard even when the script comes in on a pipe.
ask() {
  local question="$1" default="$2" answer=""
  if [ "$ASSUME_YES" = "1" ]; then return 0; fi
  if [ ! -r /dev/tty ]; then [ "$default" = "y" ]; return; fi
  if [ "$default" = "y" ]; then printf '%s [Y/n] ' "$question"; else printf '%s [y/N] ' "$question"; fi
  read -r answer < /dev/tty || answer=""
  answer="$(printf '%s' "$answer" | tr '[:upper:]' '[:lower:]')"
  if [ -z "$answer" ]; then answer="$default"; fi
  [ "$answer" = "y" ] || [ "$answer" = "yes" ]
}

while [ $# -gt 0 ]; do
  case "$1" in
    --yes|-y) ASSUME_YES=1 ;;
    --no-open) OPEN_AT_END=0 ;;
    --no-app) MAKE_APP=0 ;;
    --uninstall) UNINSTALL=1 ;;
    --wheel)
      [ $# -ge 2 ] || fail "--wheel needs a file name."
      WHEEL="$2"; shift ;;
    --wheel=*) WHEEL="${1#--wheel=}" ;;
    --help|-h) usage; exit 0 ;;
    *) fail "Unknown option: $1 (try --help)" ;;
  esac
  shift
done

[ "$(uname -s)" = "Darwin" ] || fail "This script is for macOS. On Linux, see the README section on pipx."
if [ "$(id -u)" = "0" ]; then fail "Run this as your own user, not with sudo. Homebrew refuses to run as root."; fi

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

find_brew() {
  if command -v brew >/dev/null 2>&1; then command -v brew; return; fi
  for candidate in /opt/homebrew/bin/brew /usr/local/bin/brew; do
    if [ -x "$candidate" ]; then printf '%s\n' "$candidate"; return; fi
  done
  return 1
}

pipx_bin_dir() {
  local dir=""
  dir="$(pipx environment --value PIPX_BIN_DIR 2>/dev/null || true)"
  if [ -z "$dir" ]; then dir="$HOME/.local/bin"; fi
  printf '%s\n' "$dir"
}

# Browsers rename downloads: "name.whl.zip", "name (1).whl", "name-1.whl". pipx only takes the real
# name, so hand it a copy under that name. Prints the path to install from.
wheel_with_real_name() {
  local file="$1" base="" real=""
  base="$(basename "$file")"
  real="$(printf '%s\n' "$base" | sed -n 's/^\(offline_ai_archive-[0-9][0-9A-Za-z.]*-py3-none-any\)[^/]*\.whl\(\.zip\)\{0,1\}$/\1.whl/p')"
  if [ -z "$real" ] || [ "$real" = "$base" ]; then printf '%s\n' "$file"; return; fi
  cp "$file" "$WORK_DIR/$real"
  printf '%s\n' "$WORK_DIR/$real"
}

# ---------- uninstall ----------
if [ "$UNINSTALL" = "1" ]; then
  if BREW="$(find_brew)"; then eval "$("$BREW" shellenv)"; fi
  say "Removing $APP_NAME"
  if command -v pipx >/dev/null 2>&1 && pipx list --short 2>/dev/null | grep -q "^$PACKAGE "; then
    pipx uninstall "$PACKAGE"
  else
    note "The app was not installed with pipx."
  fi
  if [ -d "$APP_DIR" ]; then rm -rf "$APP_DIR"; note "Removed $APP_DIR"; fi
  note "Left in place: your settings and keys in ~/Library/Application Support/$APP_NAME,"
  note "your archive folder, and the Homebrew tools ($BREW_FORMULAS)."
  exit 0
fi

# ---------- pick what to install ----------
SOURCE=""
WORK_DIR="$(mktemp -d)"
trap 'rm -rf "${WORK_DIR:?}"' EXIT
if [ -n "$WHEEL" ]; then
  [ -f "$WHEEL" ] || fail "No wheel at $WHEEL"
  SOURCE="$(cd "$(dirname "$WHEEL")" && pwd)/$(basename "$WHEEL")"
elif [ -f "$SCRIPT_DIR/../../pyproject.toml" ] && grep -q "^name = \"$PACKAGE\"" "$SCRIPT_DIR/../../pyproject.toml"; then
  SOURCE="$(cd "$SCRIPT_DIR/../.." && pwd)"
else
  for folder in "$SCRIPT_DIR" "$HOME/Downloads"; do
    # The newest wheel in the folder, so a fresh download wins over an old one.
    found="$(ls -t "$folder"/offline_ai_archive-*.whl "$folder"/offline_ai_archive-*.whl.zip 2>/dev/null | head -n 1 || true)"
    if [ -n "$found" ]; then SOURCE="$found"; break; fi
  done
fi
if [ -z "$SOURCE" ]; then
  fail "No app to install. Download offline_ai_archive-<version>-py3-none-any.whl from the GitHub release into the same folder as this script (or into Downloads), or pass --wheel FILE.whl."
fi

say "Installing $APP_NAME on this Mac"
note "From: $SOURCE"
if [ -f "$SOURCE" ]; then SOURCE="$(wheel_with_real_name "$SOURCE")"; fi

# ---------- Homebrew ----------
if ! BREW="$(find_brew)"; then
  say "Homebrew is not installed"
  note "Homebrew installs the tools the app uses. Its installer comes from $BREW_INSTALL_URL"
  note "and may ask for your Mac password and to install Apple's command line tools."
  ask "Install Homebrew now?" "n" || fail "Homebrew is needed. Install it from https://brew.sh and run this script again."
  if [ "$ASSUME_YES" = "1" ]; then export NONINTERACTIVE=1; fi
  /bin/bash -c "$(/usr/bin/curl -fsSL "$BREW_INSTALL_URL")"
  BREW="$(find_brew)" || fail "Homebrew finished but brew was not found. Open a new Terminal window and run this script again."
fi
eval "$("$BREW" shellenv)"
BREW_PREFIX="$("$BREW" --prefix)"
note "Homebrew: $BREW_PREFIX"

# ---------- tools ----------
say "Installing Python and the download tools with Homebrew"
missing=""
for formula in $BREW_FORMULAS; do
  if "$BREW" list --formula "$formula" >/dev/null 2>&1; then
    note "$formula is already installed"
  else
    missing="$missing $formula"
  fi
done
if [ -n "$missing" ]; then
  # shellcheck disable=SC2086 # one word per formula
  "$BREW" install $missing
fi
git lfs install --skip-repo >/dev/null
note "Git LFS is set up for your user"

PYTHON="$("$BREW" --prefix "$PYTHON_FORMULA")/bin/python3.13"
[ -x "$PYTHON" ] || fail "Python 3.13 from Homebrew was not found at $PYTHON"

# ---------- the app ----------
say "Installing the app with pipx"
pipx install --force --python "$PYTHON" "$SOURCE"
say "Adding the Hugging Face downloader and the menu bar icon"
pipx inject --force "$PACKAGE" "${EXTRA_PACKAGES[@]}"
pipx ensurepath >/dev/null 2>&1 || true
BIN_DIR="$(pipx_bin_dir)"
APP_BIN="$BIN_DIR/$PACKAGE"
[ -x "$APP_BIN" ] || fail "pipx finished but $APP_BIN is missing."
note "$("$APP_BIN" --version)"

# ---------- Applications entry ----------
if [ "$MAKE_APP" = "1" ]; then
  say "Adding $APP_NAME to ~/Applications"
  mkdir -p "$APP_DIR/Contents/MacOS" "$APP_DIR/Contents/Resources"
  version="$("$APP_BIN" --version | awk '{print $NF}')"
  cat > "$APP_DIR/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>$APP_NAME</string>
  <key>CFBundleDisplayName</key><string>$APP_NAME</string>
  <key>CFBundleIdentifier</key><string>local.offline-ai-archive</string>
  <key>CFBundleVersion</key><string>$version</string>
  <key>CFBundleShortVersionString</key><string>$version</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>launcher</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>LSUIElement</key><true/>
</dict>
</plist>
PLIST
  {
    printf '#!/bin/bash\n'
    printf '# Opens %s. Made by install-macos.sh; running the script again rewrites it.\n' "$APP_NAME"
    printf 'APP_BIN=%q\n' "$APP_BIN"
    printf 'BREW_PREFIX=%q\n' "$BREW_PREFIX"
    printf 'LOG_FILE=%q\n' "$LOG_FILE"
    cat <<'LAUNCHER'
# Apps opened from Finder get a short PATH, so add Homebrew's tools (git, git-lfs, aria2, par2).
export PATH="$BREW_PREFIX/bin:$BREW_PREFIX/sbin:$PATH"
# Older macOS passes a -psn_ process id; drop it and keep any real options.
args=()
for arg in "$@"; do
  case "$arg" in -psn_*) ;; *) args+=("$arg") ;; esac
done
mkdir -p "$(dirname "$LOG_FILE")"
# The menu bar icon has Open, Pause queue and Quit. When this version already runs, the app opens it
# in the browser instead; an older copy or another program on the port gets a message on screen.
exec "$APP_BIN" ${args[@]+"${args[@]}"} tray >>"$LOG_FILE" 2>&1
LAUNCHER
  } > "$APP_DIR/Contents/MacOS/launcher"
  chmod 755 "$APP_DIR/Contents/MacOS/launcher"
  note "Open it from Launchpad, Spotlight or ~/Applications. It runs in the menu bar."
fi

# ---------- done ----------
say "Done"
note "Command: $APP_BIN (open a new Terminal window for it to be on your PATH)"
note "Log: $LOG_FILE"
note "Docker is optional, for Docker images in the catalog: brew install --cask docker"
note "To remove the app later: bash $0 --uninstall"
if [ "$MAKE_APP" = "1" ] && [ "$OPEN_AT_END" = "1" ]; then
  if ask "Open $APP_NAME now?" "y"; then /usr/bin/open "$APP_DIR"; fi
fi
