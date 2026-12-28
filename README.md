# Offline AI Archive

A local app that builds and looks after an offline archive of open AI models, runtimes, tools and knowledge bases. It downloads a 289-item catalog (or your own repos) into a folder you choose, on this computer, an external drive or a NAS share. It checks every file, signs what it holds, and helps you move it, back it up and run it with no network.

The app runs on your computer at http://127.0.0.1:8765 and only answers that address unless you say otherwise.

## Contents

- [Install](#install)
- [Quick start](#quick-start)
- [How it works](#how-it-works)
- [Features](#features)
- [Security model](#security-model)
- [Offline verification](#offline-verification)
- [Rebuilding with no network](#rebuilding-with-no-network)
- [Command line](#command-line)
- [Configuration](#configuration)
- [The data folder](#the-data-folder)
- [Troubleshooting](#troubleshooting)
- [Editions](#editions)
- [License](#license)
- [Development](#development)
- [Archive folder layout](#archive-folder-layout)

## Install

On Windows, use the [installer](#windows-installer). On a Mac, [one script](#macos-one-install-script) installs the tools and the app.

Every install keeps settings, keys and download state in a per-user data folder, never in the archive:

- Windows: `%APPDATA%\Offline AI Archive`
- macOS: `~/Library/Application Support/Offline AI Archive`
- Linux: `$XDG_DATA_HOME/offline-ai-archive` (usually `~/.local/share/offline-ai-archive`)

`--data-dir` or `AI_ARCHIVE_DATA_DIR` picks another folder.

### pipx (Windows, macOS, Linux)

[pipx](https://pipx.pypa.io/) installs the app in its own environment and puts the `offline-ai-archive` command on your PATH:

```
pipx install offline_ai_archive-<version>-py3-none-any.whl   # the wheel from the GitHub release
pipx install .                                                # or from a source folder
```

Then:

```
offline-ai-archive                    # start in a desktop window
offline-ai-archive --browser          # start and open the browser instead
offline-ai-archive --no-browser       # start without a window or a browser
offline-ai-archive --no-window        # same as --no-browser
offline-ai-archive --port 9000
offline-ai-archive mcp                # MCP server for AI agents, on stdin and stdout
offline-ai-archive verify /path/to/archive
offline-ai-archive sync --archive "<archive folder>"   # download everything queued, then exit
offline-ai-archive smoke --archive "<archive folder>" --offline   # local checks before the air-gap drill
offline-ai-archive drill --archive "<archive folder>" --offline   # smoke plus a saved drill report
offline-ai-archive update --archive "<archive folder>"            # check archived repos and download newer files
offline-ai-archive tray               # start with a tray icon: Open, Pause queue, Quit
offline-ai-archive --version
```

The Windows and Mac apps open a desktop window. **Open in browser** in the header, or `--browser`, opens the same app in a web browser. Docker and other headless starts use `--no-window`. If the desktop window cannot start, the app falls back to the browser. The tray icon needs the optional `pystray` and `Pillow` packages. Closing the window, Alt+F4, tray Quit, or the Quit button stops the server and exits the app.

**Settings, App version** shows the running version and checks the app's GitHub releases for a newer one. **Download and verify** saves the release file in the data folder after its SHA-256 matches `SHA256SUMS.txt`. The running app is not replaced, and the archive folder is not touched.

Put `--data-dir` before a subcommand: `offline-ai-archive --data-dir D:\archive-data mcp`.

### Windows installer

Download `OfflineAIArchive-Setup-<version>.exe` from the GitHub release and run it. It installs for your user only, so it needs no administrator rights. The default folder is `%LOCALAPPDATA%\Programs\Offline AI Archive`. Setup adds a Desktop shortcut, a Start Menu shortcut, and an uninstaller, then offers to start the app. If an older copy is still running, including one left in the tray after its window was closed, Setup closes that copy and its child processes so the files can be replaced. A portable zip of the same build is attached too. Double-clicking the installed app opens a desktop window, and closing that window ends the app. It writes its log to `offline-ai-archive.log` in the data folder. For the commands above, use `offline-ai-archive.exe`, which is in the same folder as the app and prints in the terminal. The uninstaller leaves the data folder alone, so a reinstall keeps your folder choice and your signing key. Until the build is code signed, SmartScreen warns that the publisher is unknown.

### macOS: one install script

`install-macos.sh` sets up everything on a Mac in one go. Download it and `offline_ai_archive-<version>-py3-none-any.whl` from the GitHub release into the same folder (Downloads is fine), then run it in Terminal:

```
bash ~/Downloads/install-macos.sh
```

It does four things:

1. Installs Homebrew if it is missing, after asking. Homebrew's own installer may ask for your Mac password.
2. Installs Python 3.13, pipx, git, git-lfs, aria2 and par2 with Homebrew, skipping any already there, and runs `git lfs install`.
3. Installs the app with pipx, plus the Hugging Face downloader and the `pystray` and `Pillow` packages for the menu bar icon.
4. Adds **Offline AI Archive** to `~/Applications`, so it opens from Launchpad, Spotlight or Finder. It runs in the menu bar with Open, Pause queue and Quit, and writes its log to `~/Library/Logs/Offline AI Archive.log`.

If the browser saved the wheel as `.whl.zip` or added a number to its name, the script still finds it. From a source folder, `bash packaging/macos/install-macos.sh` installs that folder instead. `--wheel FILE.whl` picks a wheel, `--yes` answers every question with yes, `--no-open` skips opening the app at the end, and `--no-app` skips the Applications entry. Running it again updates the app: quit the running one from its menu bar icon first, or the new version says that an older one is still open. `--uninstall` removes the app and its Applications entry, and leaves your settings, your archive and the Homebrew tools alone. Docker is optional, for the Docker images in the catalog: `brew install --cask docker`.

### macOS and Linux

The app runs the same way on macOS (Apple silicon and Intel) and Linux. On a Mac, the install script above is the easiest way. Otherwise use pipx with the wheel from the release, or `./start.sh` from a source folder. Things that differ from Windows:

- **Python:** the `python3` that comes with the macOS command line tools is 3.9, which is too old. Install 3.11 or newer with `brew install python@3.13` or from python.org. `start.sh` looks for `python3.13`, `python3.12` and `python3.11` before `python3`, and `AI_ARCHIVE_PYTHON` picks one by path. On Debian and Ubuntu, also install `python3-venv`.
- **pipx:** `brew install pipx` on macOS, `sudo apt install pipx` or `sudo dnf install pipx` on Linux.
- **Archive on a NAS:** mount the share first. On macOS use Finder, Go, Connect to Server with `smb://nas/share`, and it appears under `/Volumes`. On Linux, mount it in your file manager or in `/etc/fstab`. The folder browser lists `/Volumes` on macOS, and `/media/<user>`, `/run/media/<user>`, `/mnt` and your desktop's network shares on Linux.
- **Choose folder:** opens Finder on a Mac. Linux uses `zenity` or `kdialog` when one is installed, and the app's own folder browser otherwise.
- **Commands to copy:** shown in sh form, such as `AI='/Volumes/share/AI Archive'` and `"$AI/01-llms/..."`, with `curl` in place of `curl.exe`. Items that only run on Windows say so.
- **Installing tools:** the Setup page uses Homebrew on macOS, and apt, dnf or pacman on Linux. It never asks for a password: if sudo needs one, it shows the command to run in a terminal.
- **Saved Hugging Face token:** kept in a file in the data folder that only your user account can read.
- **Desktop notifications:** macOS shows them through Script Editor, so allow Script Editor in System Settings, Notifications. Linux needs `notify-send` (the `libnotify-bin` package).
- **Tray icon:** works on macOS. GNOME needs the AppIndicator extension to show it.
- **Shut down when done:** macOS asks once for permission to control System Events. Linux runs `shutdown -h +2`, which some systems only allow for an administrator.
- **Finder and Explorer files:** `.DS_Store`, the `._name` copies macOS leaves on shares and exFAT drives, Spotlight and Trash folders, `Thumbs.db` and `desktop.ini` are left out of checksums, the manifest and the scrub, so browsing the archive on a Mac never makes a check fail.
- **Nightly sync:** `offline-ai-archive sync --help` shows a crontab line for macOS and Linux beside the Windows task.

### Docker

```
docker run -p 127.0.0.1:8765:8765 -v /path/to/archive:/archive -v ai-archive-data:/app/data ghcr.io/<owner>/<repo>:<version>
```

Publish the port on 127.0.0.1 only. The image starts through the app's own launcher, so the same network checks run as on a desktop: it answers this computer (Docker's gateway, set with `AI_ARCHIVE_TRUSTED_CLIENTS=gateway`) and refuses every other caller unless you set `AI_ARCHIVE_ALLOW_NETWORK=1`. It includes git, Git LFS, curl, aria2 and par2. Set `TZ` (for example `-e TZ=America/Chicago`) so the download window follows your clock. The image has a health check on `/api/health`, and the shipped catalog is inside the image, so a newer image is never hidden by an older catalog in the data volume.

### From source

Install Python 3.11 or newer, then run `start.bat` or `start.ps1` on Windows, or `./start.sh` on macOS and Linux. They make a `.venv` folder, install the pinned packages from `requirements.lock` and start the app. If PowerShell blocks `start.ps1`, run `powershell -ExecutionPolicy Bypass -File .\start.ps1`.

### Building the installers

Pushing a tag such as `v9.0.2` runs `.github/workflows/release.yml`, which attaches the wheel and source package, the Windows app folder, installer and portable zip (PyInstaller and Inno Setup, from `packaging/windows/`), the Mac app zip and DMG, the Mac install script, the Docker image, `SHA256SUMS.txt`, and a Cosign bundle for each file. GitHub also stores a build provenance attestation for each artifact. Run it by hand from the Actions tab to build without publishing. How to verify those files is in [docs/VERIFY-RELEASE.md](docs/VERIFY-RELEASE.md).

To build the Windows installer yourself:

```
python -m pip install --require-hashes -r requirements.lock
python -m pip install pyinstaller "pywebview>=5.0" "pystray>=0.19,<1" "Pillow>=10,<13"
python -m PyInstaller packaging/windows/offline-ai-archive.spec --noconfirm
iscc /DAppVersion=9.0.2 packaging\windows\installer.iss
```

To sign the Windows build, add signing secrets and the workflow signs the app and the installer. A `.pfx` uses `WINDOWS_CERT_PFX` (the file, base64 encoded) and `WINDOWS_CERT_PASSWORD`. Azure Artifact Signing (Trusted Signing) uses `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET`, `AZURE_SIGNING_ENDPOINT`, `AZURE_SIGNING_ACCOUNT` and `AZURE_CERT_PROFILE`. Without those secrets the builds are published unsigned. Step by step setup is in [docs/WINDOWS-SIGNING.md](docs/WINDOWS-SIGNING.md). An EV certificate on a hardware token needs a cloud signing service such as Azure Artifact Signing.

To sign and notarize the Mac app and DMG, add `MACOS_CERTIFICATE_P12`, `MACOS_CERTIFICATE_PASSWORD` and `MACOS_SIGNING_IDENTITY`, plus either the App Store Connect API key secrets or the Apple ID notarization secrets. Step by step setup is in [docs/MACOS-SIGNING.md](docs/MACOS-SIGNING.md). Without those secrets the Mac zip and DMG are published unsigned. The install script remains the usual way to set up a Mac, and it still makes the Applications entry on that computer.

## Quick start

1. Start the app. It opens on **Home**, and the first time it shows **Set up your archive**.
2. **Choose a folder.** Pick the drive or folder where the archive will live, such as `D:\AI Archive` or `\\nas\share\AI Archive`. **Choose Folder** and **Browse** open the usual folder window for this computer: Windows Explorer (Network, mapped drives, Quick Access, and UNC paths), Finder on a Mac, or the desktop folder dialog on Linux. You can also paste a path, and a folder that is not there yet is created when the location allows it. In Docker, or when the page is opened from another computer, the app cannot show that desktop dialog, so paste the path or use the in-app folder browser. Nothing is written until you pick one. You can also set `AI_ARCHIVE_BASE` before starting. If Windows asks for the share's user name and password, that prompt comes from Windows, not from the app. Deep folders past the old 260 character limit work on Windows, and direct downloads only appear under their final name once the share has confirmed the whole file.
3. **Pick what to get.** Choose a starter set (a survival kit, chat and coding on a GPU, images and video, a security lab, a workstation or the full archive), or open **Plan a drive** to size a plan to your drive, your GPU memory and your RAM.
4. **Download.** Start the downloads and watch them in **Queue**. Downloads resume after a restart or a dropped connection.
5. **Verify and prove.** When they finish, open **Verify and prove** and export the archive manifest, the AI bill of materials and the attestations. They are signed, so the archive can be checked on any computer, even one with no network.

Before a gated download, accept the license on Hugging Face, then run `hf auth login` or paste a token in Settings. A pasted token stays in memory unless you tick **Remember token on this computer** in Settings.

## How it works

The app is a small web server written in Python (FastAPI). Start it and it serves one page at http://127.0.0.1:8765 in your browser. Everything you click in that page is a call to the app's own `/api/` on this computer. There is no cloud service and no account: the app talks to the internet only to fetch the files you queue, the checksums that prove them, and the catalog feed or update checks you turn on.

### The catalog

`data/catalog.json` ships with the app and lists 289 items in 12 suites, from frontier LLMs to runtimes, tools and knowledge bases. Each suite has its own numbered folder in the archive, such as `01-llms` or `12-cyber-security`. Each item says where it comes from (a Hugging Face repo, a GitHub repo, a file URL, a pip package, a Docker image, ModelScope, Ollama or Civitai), how to fetch it, its license, size, tier and tags, and the folder it lands in. Packs are numbered groups of items that you can queue in one go. Repos you add yourself are kept in `custom_items.json` and behave like catalog items. A newer signed catalog from the feed replaces the shipped one only after you apply it. The Catalog refresh workflow runs every Monday and on demand: it checks Hugging Face and GitHub for new or updated models, validates the catalog, bumps the version date, and opens a pull request when something changed. It never pushes to `main`.

### The life of a download

1. **Queued.** Adding an item writes a record in `_archive_state.json` in the archive folder. Download rules run first, so a blocked item never reaches the queue.
2. **Waiting for a slot.** The queue starts items up to **Max simultaneous downloads** (2 by default). It holds back while the clock is outside the download window, while free space is under the floor (20 GB by default), or while you have paused it. The speed cap is shared by every running download.
3. **Downloading.** The right tool runs for the item: `hf download` for Hugging Face, `git` for repos (with Git LFS files fetched in full), HTTP with range resume into a `.partial` file (optionally aria2 with several connections), `pip download` for wheels pinned to one Python version and platform, `docker save` for images, and each source's own method for ModelScope, Ollama and Civitai. Every line of output goes to `.logs/<item id>.log` in the archive, which rotates at 2 MB.
4. **Verifying.** When the transfer ends, the app records the exact revision it got, lists the file formats, scans pickle files, and checks every file it can against the hash the source publishes. `hf cache verify` then gives a second opinion. A file that does not match is downloaded again a set number of times, then the item is marked failed.
5. **Completed or failed.** A completed item shows its checks and safety labels. A failed item shows why, keeps its log, and can be retried. A crash while checking never marks an item completed.

Items can also be **Paused**, **Cancelled**, **Skipped** or marked **On NAS** when you copied the files by hand. Completed and On NAS both count as done.

### Restarts and dropped connections

The state file is written to a temporary file, flushed to disk and renamed, so a power cut leaves the last good copy. The app also keeps `_archive_state.json.bak`. If the state file is damaged, the app starts from the backup, moves the damaged copy aside and says so on Home.

Only one copy of the app, or one `sync` run, writes to an archive at a time. The writer keeps `_archive_lock.json` in the archive folder up to date. A second copy on this or another computer opens the archive read only and says which computer holds it, and `sync` exits with code 4. A lock that has not been updated for five minutes is treated as left over from a crash.

A direct download only finishes when every byte the server promised has arrived. A resume asks the server to send the rest only if the file is still the same one, so new bytes are never joined onto an older file. On the next start, an item that was downloading goes back to the queue and resumes from what is on disk, and an item that was verifying runs its check again without downloading. A direct file only gets its final name once the whole file has been written and confirmed, so a half file never looks finished.

### Where things live

- **The archive folder** holds the downloads and everything that describes them: the state file, logs, custom items, manifests, the bill of materials, attestations and repair data. Move it to another computer and it still makes sense.
- **The data folder** holds what belongs to this computer and this user: settings, the signing key, saved tokens and indexes. It is never written into the archive. See [The data folder](#the-data-folder).

### Proof

Exports are signed with an Ed25519 key that the app makes once in `data/signing/`. The archive manifest lists every file with its size and SHA-256, plus two ways to get each item back: `restore_command`, the online recipe that made it, and `offline_restore`, how to use the copy already in the archive. The AI bill of materials and the per-item attestations are signed with the same key. Anyone with the public key, `ARCHIVE-MANIFEST.pub`, can check the archive with no network.

### Background work

While the app runs, it keeps the queue moving and, if you turned them on in Settings, watches upstreams for changes, checks for model updates and new catalog versions, re-reads archived files on a slow schedule to catch silent damage (the scrubber), mirrors to a second drive on a schedule, and exports the manifest after the queue empties. Set `AI_ARCHIVE_AUTOSTART=0` to start with all of these stopped.

## Features

The sidebar groups the app the same way.

### Start

- **Home** shows storage, what is downloading, what needs a look and quick actions. The page updates only what changed, slows down while its tab is hidden, and shows a banner when the app stops or restarts.
- **Setup check.** Before a starter set or plan is queued, the app lists what this computer is missing for that selection: tools such as `hf`, git, Git LFS or Docker, gated models whose license you still need to accept on Hugging Face (with links), and a FAT32 drive that cannot hold the files over 4 GB. When free space cannot be measured, for example on a share that is offline, the queue asks before it goes ahead instead of assuming there is room.
- **Plan a drive** picks the catalog items that fit a drive and the computer that will run them, with a plain reason for every item it picks or leaves out. It uses the memory read from a GGUF file's header or the model card when it has one, including a KV-cache estimate from the header's layer and head counts, and only falls back to a guess from the file size. **Detect this computer** fills RAM, GPU memory and drive size when the system reports them, including NVIDIA, AMD and Apple Silicon. Each planned model is marked comfortable, tight, too large, or unknown, and a model that fits only by spilling into system RAM is not marked as a comfortable GPU fit. Starter sets are ready-made plans that keep working as the catalog changes.

### Get models

- **Packs** queues a numbered pack or single items. A pack with pickle files, gated repos or restricted licenses says so before it starts.
- **Catalog** groups items by category and by maker, with filters for suite, tier, status, license and safety labels. A GGUF from a quantizer is filed under the model's maker, with its encoders, VAEs and companion files. Mark anything you copied by hand as On NAS so the queue skips it.
- **Uncensored models** live in suite 11 (folder `11-uncensored`): every public OBLITERATUS model, the OBLITERATUS and Heretic tools that make them, and the most used abliterated and uncensored builds from other makers. Each row carries the Uncensored tag, which shows as a badge, and the Uncensored filter in the Catalog shows only them or hides them. The drive planner and the starter packs leave them out unless you tick Include uncensored models or pick the full archive.
- **Cyber security models** live in suite 12 (folder `12-cyber-security`): DeepHat, CyberPal, Lily, Imperum, BugTraceAI, REDCELL, RavenX and other security, pentest and threat analysis models, each with its license checked on its repo page. Every row carries the Cyber security tag, and so do Foundation-Sec, WhiteRabbitNeo and CyberStrike in the other suites. Rows built on an uncensored base carry the Uncensored tag too. Pick Cyber security models under Collection in the Catalog to see them all together.
- **Favorites and lists**: tap the star on any catalog row to keep it in Favorites, and make named lists to group models. They are copied to `_collections.json` in the archive, so a restore from the archive alone brings them back, and the app reads that copy if the local file is missing or damaged. Pick Favorites or a list under Collection to see only those rows. A list can be queued in one go, planned against a drive size, exported to a file and imported on another machine, where rows are matched by id, catalog key or repo.
- **Add Repo / Model** takes a Hugging Face repo, GitHub repo or direct file URL. Inspect fetches the name, license, gated flag, size and file list so you can take a full snapshot or one GGUF. **Batch Import** takes one per line. Custom repos are kept in `data/custom_items.json` and mirrored to `custom_items.json` in the archive.
- **Search** searches model cards, READMEs and the catalog offline. The index is a SQLite database in the data folder, never in the archive.
- **Updates** checks the signed catalog feed and new releases from the major model makers on a schedule you set. Nothing is added or downloaded until you apply an update.
- **Update** checks every archived repo for a newer revision and queues the files that changed. Downloads resume and are verified the usual way. Pinned items are left alone. Turn on **Refresh archived models every day** in Settings and pick a local time. If that time passes while the app is closed, the refresh runs as soon as the app opens again, once for that day.

### Downloads

- **Queue** pauses, resumes, cancels, retries and reorders downloads. Set how many run at once, a global MB/s cap, a clock window such as 22:00 to 07:00, and a free-space floor that pauses the queue.
- Hugging Face snapshots resume with `hf download`, git pulls an existing clone, and HTTP uses range resume. Plain file URLs can use aria2 with 1 to 16 connections per file.
- Each item can be pinned to a commit or image digest. The app records the resolved revision, flags upstream changes and can download only the files that changed.
- **Download rules** (in Verify and prove) block items by license type, pickle risk, gated access or size before they are queued, with an allow list.
- **Manual installs** lists the installers to check off by hand, such as LM Studio, CUDA, drivers, Python and Visual Studio Build Tools. Python and LM Studio have fixed links from their makers, so **Download into archive** saves them into `10-glue/installers/<item id>/` with their sizes checked and their hashes recorded. CUDA and the GPU driver use guided capture: follow the steps, paste the NVIDIA https link, then **Download into archive**, or copy a file you already downloaded. Each capture writes hashes and `CAPTURE.json`. The app never runs an installer, and ticking a row off stays yours.
- **Space and delete.** Home **Storage** shows measured **Archive space used** for the whole archive folder next to **Free on drive**. The total is counted in the background and cached, and the line says when the count is still scanning or partial. **Space used** on a catalog row shows what that item takes on disk. **Delete files** removes the item's own files after you type its id, refuses while it is downloading, never follows a link, and leaves nested child items in place. A folder that another item also owns is left alone. In **Review upstream changes**, **Delete files removed upstream** removes only the files that a fresh comparison lists as gone upstream.
- **Alerts** send desktop notifications or a webhook when the queue finishes, an item fails for good, free space runs low or an upstream changes. A post-queue hook can run a custom command, which stays locked until you add `"allow_post_queue_command": true` to `data/user_config.json` on this computer.

### Protect

**Verify and prove:**

- **Checksums.** With **Auto-verify upstream checksums** on (the default), each download is checked against the Hugging Face LFS SHA-256, the GitHub release digest or the release's checksum file, then by `hf cache verify` as a second opinion. Mismatches are retried and then flagged. `SHA256SUMS` files can be made and checked per folder.
- **Archive manifest.** `ARCHIVE-MANIFEST.json` and `SHA256SUMS`, signed with an Ed25519 key kept in the data folder (`data/signing/`). Offline verify checks every file and the signature with no network. Export runs in the background with progress and can be stopped. It keeps a hash cache in the data folder, so files whose size and time have not changed are not read again. A full export reads everything.
- **Signing key.** In Settings, **Back Up Key** seals the key with a passphrase of at least 12 characters into a file you can keep with the archive. **Restore** brings it back on a new computer. **Rotate** makes a new key and keeps the old one trusted, and you can add other public keys to trust, so older archives still check.
- **AI bill of materials.** `AI-BOM.cdx.json`, a signed CycloneDX 1.6 ML-BOM with each item's source, revision, license, package URL and file digests.
- **Attestations.** One signed in-toto statement per item in `ATTESTATIONS/`, in a DSSE envelope, recording where the files came from and which checks they passed.
- **Pickle scan.** Reads `.bin`, `.pt`, `.ckpt`, `.pkl`, `.joblib`, `.dill` and NumPy `.npy` and `.npz` files without loading them and flags anything that could run code when the model is loaded. NumPy files that hold plain numbers are passed as data. Keras files (`.keras`, `.h5`) get a Keras code label, and repos with their own modeling code or an `auto_map` (the ones that need `trust_remote_code`) get a Runs repo code label. Safety labels then come from what is on disk. A new archive stops a download whose scan finds code that runs on load. An archive that saved its download rules before v9 keeps them as they were.
- **Required files.** A model download fails when its `config.json`, tokenizer or license file did not arrive, even when the source published no checksum for that file.
- **Find a file by SHA256.** Paste a hash in Verify and prove to see which archive file has it, from the manifest, the hash cache or the upstream checksums.
- **License report.** A CSV of each item's license, license type, gated access and pickle risk.
- **Compliance pack.** One action writes `COMPLIANCE-PACK/` and `COMPLIANCE-PACK.zip` with the manifest, AI-BOM, attestations, license report, and the latest smoke or drill report.

**Backup and move:**

- **Mirror to a second drive.** Copies every file in the signed manifest, skips matches, checks each copy and never deletes on the target.
- **Repair files.** With the optional `par2` tool installed and a size set in Settings (0 is off, up to 30 percent), the app builds PAR2 repair data for a folder in `.parity/` beside it. A file the health check reports as changed can be rebuilt from it, and the damaged copy is kept until the rebuilt one matches its recorded hash. At 5 percent, a 10 TB archive needs about 500 GB more space.
- **Restore.** A drill proves the mirror can stand in for the archive, then copies missing or damaged files back. A restore needs a manifest signed by this computer's key.
- **Save space.** Finds identical files and hard-links them, checking each file again just before it changes.
- **Transfer packs.** Splits the archive into signed, checksummed chunks for a USB drive or a one-way link, and rebuilds it on the far side.
- **Build a drive to give away.** Copies chosen items to another drive with a fresh signed manifest, `README-FIRST.txt` and `LICENSES.csv`. Items whose license does not plainly allow passing them on are left off unless you include them.

### Use

- **Run models** hands archived models to a local runtime without downloading anything. Ollama gets a Modelfile written in the data folder, LM Studio gets a link in its models folder, and llama.cpp and vLLM get the command line to run. **Run archived model** starts a managed `llama-server` on this computer, health-checks it, and **Stop** shuts it down cleanly.
- **AI agents over MCP.** `offline-ai-archive mcp` (or `python -m app.mcp_server`) lets an agent such as Claude Desktop read the archive with the tools `archive_summary`, `list_items`, `get_item`, `plan_archive`, `check_policy`, `pickle_scan_status` and `verify_archive_proof`. None of them changes anything. `queue_items` adds up to 20 catalog items to the queue, only while **Let AI agents queue downloads** is on in Settings and the app is running.

```json
{
  "mcpServers": {
    "offline-ai-archive": {
      "command": "offline-ai-archive",
      "args": ["mcp"]
    }
  }
}
```

From a source folder, use `"command": "python"` with `"args": ["-m", "app.mcp_server"]`, and set `"cwd"` to the source folder. Add `"--archive", "D:\\AI Archive"` to the args to read a folder other than the one chosen in the app.

### Settings

The archive folder, download limits and engine, checks, alerts, access tokens for gated repos, AI agent access, the LM Studio models folder, the catalog feed, the edition and license, team mode and the audit log, and presets with export and import. An imported backup goes through the same checks as settings you change by hand, and it can never turn on agent access.

## Security model

- **Launch token.** Every `/api/` call needs the `X-Archive-Token` header. The token is new on every launch and is put only into the page the app serves (set `AI_ARCHIVE_TOKEN` for a fixed one in scripts). The app answers only for `127.0.0.1`, `localhost` and `[::1]`, which blocks DNS rebinding, and refuses changes sent from other sites. List extra names in `AI_ARCHIVE_ALLOWED_HOSTS`.
- **Network access.** The app refuses to listen on a network address unless you pass `--allow-network` (or set `AI_ARCHIVE_ALLOW_NETWORK=1`). With team mode off, anyone who can reach the port has full control, so the app warns at startup. Listen on the network only with team mode on, behind a firewall or a reverse proxy you control.
- **Agent token.** When agent queueing is on, the app writes a separate token to `data/agent_token.json`, readable only by your user. It opens the agent queue endpoint and nothing else, only from this computer, and is deleted when the switch goes off or the app quits.
- **Team mode.** Turned on from this computer, it adds named users with scrypt-hashed passwords and three roles: viewer (reads, changes nothing, and cannot see the webhook, command or feed settings), operator (also queues downloads and runs checks, scans and exports) and admin (everything, including settings, users, policy and the license). Sessions use an HttpOnly, SameSite=Strict cookie and end on restart. While team mode is on, the launch token works only from this computer, and never through a proxy.
- **Audit log.** In team mode every change and every refused request is written to a hash-chained log. Editing, removing or reordering a line breaks the chain, and **Verify chain** in Settings reports the first line that no longer fits.
- **Files.** The app writes only inside the archive folder you chose and its own data folder. "Open folder" shows a file in Explorer or Finder and never runs it.

## Offline verification

These commands need only Python with the app installed or a source folder, and no network. Pass a trusted data folder or public key to require the archive's own key. Without one, a valid signature from a key the command does not know is reported as untrusted.

```
python -m app.signing "<archive folder>" [trusted data folder]
python -m app.aibom verify "<archive folder>" [trusted data folder | key.pem]
python -m app.attest verify "<archive folder>" [trusted data folder | key.pem] [--no-files]
python -m app.transfer verify PACK_DIR [--trust KEY.pub]
python -m app.transfer unpack PACK_DIR DEST_DIR [--trust KEY.pub]
python -m app.pickle_scan <file or folder>
offline-ai-archive verify "<archive folder>"
```

Each exits 0 when everything checks out.

## Rebuilding with no network

This is the drill for an air-gapped computer that has only the archive drive.

1. **Check the drive.** Run `offline-ai-archive drill --archive "<archive folder>" --offline`. It runs the same local checks as `smoke --offline`: the manifest's hashes and sizes, that no git work tree still holds Git LFS pointer files, that each wheel folder matches its `WHEELS.lock.json`, that Docker image tars are real, that the manual installers were captured, and that archived GGUF files load. When llama.cpp or Ollama is installed, the drill invokes a small GGUF. When neither binary is installed, or a file is larger than 256 MB, it reads only the GGUF header and says `NOT TESTED` or `PARTLY TESTED` instead of `PASS`. It opens no network connection. The drill saves `drill-report.json` and `drill-checklist.txt` in the data folder. The checklist is in [docs/AIRGAP-DRILL.md](docs/AIRGAP-DRILL.md).
2. **Check the signatures.** Run `offline-ai-archive verify "<archive folder>"`, or the `python -m app.signing` commands above with a trusted public key.
3. **Install the tools.** The installers you captured by hand are in `10-glue/installers/` with their hashes. Install Python, Git and the drivers from there first.
4. **Install Python packages.** Each wheel folder was downloaded for one Python version and platform, chosen in Settings. Install with `pip install --no-index --find-links <wheel folder> <packages>`, which is the `offline_restore` line for that item in `ARCHIVE-MANIFEST.json`.
5. **Load images and models.** Docker images load with `docker load -i <file>`. Model folders are ready as they are: point Ollama, LM Studio, llama.cpp or vLLM at them, or use **Run models** in the app.

Every item's `offline_restore` line in the manifest says exactly what to do with that item, and `windows_command` gives the same line with Windows paths.

## Command line

```
offline-ai-archive                      Start the app in a desktop window
offline-ai-archive --browser            Start the app and open it in a browser
offline-ai-archive --no-browser         Start the app without a window or a browser
offline-ai-archive --no-window          Same as --no-browser
offline-ai-archive --port 9000          Use another port (default 8765)
offline-ai-archive --data-dir <folder>  Keep settings, keys and state somewhere else
offline-ai-archive tray                 Start with a tray icon: Open, Pause queue, Quit
offline-ai-archive sync                 Download everything queued, then exit
offline-ai-archive verify <folder>      Check an archive's signed manifest
offline-ai-archive smoke --archive <f>  Run the offline smoke checks
offline-ai-archive drill --archive <f>  Run the air-gap drill and save the report
offline-ai-archive update               Check archived repos and download newer files
offline-ai-archive mcp                  Run the MCP server for AI agents
offline-ai-archive recipe list          Show the 256 GB, 1 TB and 4 TB drive recipes
offline-ai-archive licenses --archive <f>  Write a Markdown license summary
offline-ai-archive --version
```

`sync` exits with code 4 when another copy holds the archive. It opens no browser and no network listener, so it suits a scheduled task or a cron job. `--archive` picks the folder, `--max-hours` stops it after a set time with the rest still queued, `--export-manifest` signs the manifest when it finishes, and `--no-download` only prints the queue. `offline-ai-archive sync --help` shows how to schedule it on Windows, macOS and Linux. From a source folder, `python -m app` takes the same arguments.

## Configuration

Most settings are changed in the app and saved in `user_config.json` in the data folder. A few things are set before the app starts:

| Variable | What it does |
| --- | --- |
| `AI_ARCHIVE_BASE` | The archive folder, before one is chosen in the app |
| `AI_ARCHIVE_DATA_DIR` | The data folder (same as `--data-dir`) |
| `AI_ARCHIVE_PORT`, `AI_ARCHIVE_HOST` | Port and address to listen on |
| `AI_ARCHIVE_ALLOW_NETWORK` | Set to `1` to allow a network address (same as `--allow-network`) |
| `AI_ARCHIVE_ALLOWED_HOSTS` | Extra host names the app answers for, comma separated |
| `AI_ARCHIVE_TRUSTED_CLIENTS` | Extra caller addresses or networks the app answers while network access is off. `gateway` means a container's gateway |
| `AI_ARCHIVE_TOKEN` | A fixed launch token for scripts, instead of a new one each launch |
| `AI_ARCHIVE_AUTOSTART` | Set to `0` to start with the queue and background checks stopped |
| `AI_ARCHIVE_CATALOG` | Use another catalog file |
| `AI_ARCHIVE_FEED_URL`, `AI_ARCHIVE_FEED_TOKEN` | A signed catalog feed and its access token |
| `AI_ARCHIVE_PYTHON` | The Python that `start.sh` should use |

The settings in the app, with their defaults:

- **Downloads:** 2 at once, no speed cap, 20 GB free-space floor, no clock window, 5 retries with a growing wait, engine chosen automatically, 4 aria2 connections.
- **Checks:** upstream checksums on, `hf cache verify` second opinion on, pickle scan on, checksum retries 2, upstream drift check every 24 hours, scrubber every 168 hours.
- **Wheels:** Python 3.12 for `win_amd64`. Pick the version and platform of the computer that will install them.
- **Repair data:** 0 percent (off).
- **Off until you turn them on:** model update checks, daily archive refresh, agent queueing, the clock window, the post-queue command, automatic manifest export, scheduled mirroring and team mode.
- **Daily archive refresh:** off, at 03:00 local time when you turn it on.

## The data folder

| File or folder | What it holds |
| --- | --- |
| `user_config.json` | Settings from the app |
| `custom_items.json` | Repos you added (also mirrored into the archive) |
| `catalog.json` | A newer catalog you applied from the feed, if any |
| `signing/` | The Ed25519 key that signs manifests, the bill of materials and attestations. Back it up |
| `hf_token.bin`, `civitai_token.bin` | Saved access tokens, only if you chose to save them. On Windows they are encrypted for your user. On macOS and Linux only your user can read them |
| `agent_token.json` | The agent queue token, only while agent queueing is on |
| `collections.json` | Favorites and lists |
| `search.db` | The offline search index |
| `checksum_cache.json` | Upstream hashes already fetched |
| `hash_cache.json` | Hashes of archive files from the last manifest export, by size and time |
| `team.json`, `audit.log` | Team users and the hash-chained audit log |
| `drift_watch.json`, `update_watch.json`, `auto_refresh.json`, `repo_refresh.json`, `scrub_baseline.json`, `mirror_schedule.json` | State for the background checks |
| `updates/` | A verified app update download, when you asked for one |
| `license.json` | An edition license file, if you added one |
| `runtimes/` | Modelfiles written for Ollama |

## Troubleshooting

- **Every button fails after a restart.** Each launch makes a new launch token, so a page left open from the last run no longer works. Reload the page.
- **Port 8765 is in use.** Another copy is running, or another program has the port. Close the other copy or start with `--port 9000`.
- **A gated download fails with 401.** Accept the license on the model's Hugging Face page with the same account as your token, then retry the item.
- **The queue paused by itself.** Free space dropped under the floor, or the clock is outside the download window. Home says when the drive is the reason. Free some space, lower the floor or change the window.
- **An item failed its check.** Open its log from the Queue. If the upstream changed the files, retry to get the new revision. If a file keeps failing, the drive or the network may be damaging data, and the scrubber and `SHA256SUMS` can tell you which.
- **A git item stays unfinished.** Some of its files are still Git LFS pointers. Install Git LFS and retry the item.
- **A tool is missing.** The tools bar shows which of `hf`, `git`, Git LFS, `curl` and `docker` (and `aria2c` or `par2` when you use them) this computer has. A missing tool has an **Install Now** button, and pressing its name shows the command to install it on your system.
- **The app says another copy holds the archive.** Close the other copy or wait for its `sync` to finish. If that computer crashed, the lock is released five minutes after its last update.
- **Where are the details?** Every item has a log at `.logs/<item id>.log` in the archive, and `_archive_state.json` holds each item's status, revision and last error.

## Editions

The app runs as the Free edition, with every feature on unless you turn license policy on. Edition keys, the signed catalog feed, drive recipes and the license summary are described in [docs/EDITIONS.md](docs/EDITIONS.md), [docs/SIGNED-CATALOG-FEED.md](docs/SIGNED-CATALOG-FEED.md) and [docs/PRO.md](docs/PRO.md).

## License

MIT. See `LICENSE`. Each model, dataset and tool in the catalog keeps its own license, shown on its row, and some are gated or non-commercial.

## Development

```
python -m pip install -r requirements-dev.txt
python -m playwright install chromium
python -m pytest
ruff check .
```

GitHub Actions runs lint and tests on Windows, macOS and Ubuntu with Python 3.11 and 3.13, starts the app with `start.sh` and installs the wheel on macOS and Ubuntu, runs the browser tests, audits the pinned packages, runs Bandit and ShellCheck, scans git history with Gitleaks, and runs CodeQL with the security-extended queries. After changing `requirements.txt`, rebuild the lock with `uv pip compile --universal --generate-hashes --python-version 3.11 -o requirements.lock requirements.txt`. Catalog refresh lives in `tools/refresh_catalog.py` and `.github/workflows/catalog-refresh.yml`. Vulnerability reports go through [SECURITY.md](SECURITY.md). Windows signing setup is in `docs/WINDOWS-SIGNING.md`. macOS signing and notarization setup is in `docs/MACOS-SIGNING.md`. Release verification is in `docs/VERIFY-RELEASE.md`.

## Archive folder layout

```
<your archive folder>/
  01-llms/ ... 10-glue/, 11-uncensored/, 12-cyber-security/
    <item folders>, with .parity/ beside a folder that has repair data
  10-glue/installers/              installers captured by hand, with SHA256SUMS
  .logs/                           one log per item
  ATTESTATIONS/                    one signed in-toto statement per item
  custom_items.json
  _archive_state.json              status, revision and checks for every item
  ARCHIVE-MANIFEST.json, ARCHIVE-MANIFEST.json.sig, ARCHIVE-MANIFEST.pub, SHA256SUMS
  AI-BOM.cdx.json, AI-BOM.cdx.json.sig
```

Wheel folders hold a `WHEELS.lock.json` beside the wheels, and finished direct downloads leave a small `.download-complete.json` marker.
