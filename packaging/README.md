# Installing Offline AI Archive

There are four ways to run the app. All of them listen on this computer only
(http://127.0.0.1:8765) unless you say otherwise.

## Windows installer

Download `OfflineAIArchive-Setup-<version>.exe` from the GitHub release and run it. It
installs for your user only, so it needs no administrator rights, and adds a Start Menu
shortcut and an uninstaller. A portable zip of the same build is attached too.

Settings, the manifest signing key and download state live in
`%APPDATA%\Offline AI Archive`. The uninstaller leaves that folder alone, so a reinstall
keeps your archive folder choice and your signing key.

Until the build is signed, Windows SmartScreen will warn that the publisher is unknown.

## pipx (Windows, macOS, Linux)

[pipx](https://pipx.pypa.io/) installs the app in its own environment and puts the
`offline-ai-archive` command on your PATH:

    pipx install offline_ai_archive-<version>-py3-none-any.whl   # from the GitHub release
    pipx install .                                                # from a source folder

Then run:

    offline-ai-archive                 # start and open the browser
    offline-ai-archive --no-browser    # start without a browser
    offline-ai-archive --port 9000
    offline-ai-archive mcp             # MCP server for AI agents, on stdin and stdout
    offline-ai-archive verify /path/to/archive
    offline-ai-archive --version

Settings live in a per-user folder: `%APPDATA%\Offline AI Archive` on Windows,
`~/Library/Application Support/Offline AI Archive` on macOS and
`$XDG_DATA_HOME/offline-ai-archive` (usually `~/.local/share/offline-ai-archive`) on Linux.
`--data-dir` or `AI_ARCHIVE_DATA_DIR` picks another folder. Put `--data-dir` before a
subcommand: `offline-ai-archive --data-dir D:\archive-data mcp`.

The app refuses to listen on a network address. `--allow-network` (or
`AI_ARCHIVE_ALLOW_NETWORK=1`) lifts that, and should only be used behind a firewall or
a reverse proxy you control.

## Docker

    docker run -p 127.0.0.1:8765:8765 -v /path/to/archive:/archive -v ai-archive-data:/app/data ghcr.io/<owner>/<repo>:<version>

The image has a health check on `/api/health`. The shipped catalog is inside the image,
so a newer image is never hidden by an older catalog left in the data volume.

## From a source folder

`start.bat` or `start.ps1` on Windows, `start.sh` on macOS and Linux. They make a
virtual environment, install the locked packages and start the app.

## Building the installers

`.github/workflows/release.yml` runs when a tag such as `v5.1.0` is pushed, and attaches
everything to that tag's GitHub release:

- the wheel and source package (`python -m build`)
- the Windows app folder (PyInstaller, `packaging/windows/offline-ai-archive.spec`), its
  installer (Inno Setup, `packaging/windows/installer.iss`) and a portable zip
- the Docker image, pushed to `ghcr.io/<owner>/<repo>:<version>` and `:latest`
- `SHA256SUMS.txt` for all of the files

Run the workflow by hand from the Actions tab to build without publishing.

To build the Windows installer on your own Windows computer:

    python -m pip install --require-hashes -r requirements.lock
    python -m pip install pyinstaller
    python -m PyInstaller packaging/windows/offline-ai-archive.spec --noconfirm
    iscc /DAppVersion=5.1.0 packaging\windows\installer.iss

### Signing

Signing needs a Windows code-signing certificate (an OV or EV certificate from a
certificate authority). Add two repository secrets under Settings, Secrets and
variables, Actions:

- `WINDOWS_CERT_PFX`: the `.pfx` file, base64 encoded
  (`[Convert]::ToBase64String([IO.File]::ReadAllBytes("cert.pfx"))` in PowerShell)
- `WINDOWS_CERT_PASSWORD`: its password

With both set, the workflow signs `OfflineAIArchive.exe` and the installer with signtool
and a timestamp. Without them, the builds are published unsigned. An EV certificate kept
on a hardware token cannot be used this way; it needs a cloud signing service instead.
