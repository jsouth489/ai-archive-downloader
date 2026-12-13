# Offline AI Archive

A local download manager for an offline AI archive. It queues a 172-item catalog of open-weight models, runtimes, tools and knowledge bases into a folder you choose, on this computer or on a NAS, in numbered packs, with resume, speed caps, and hash checks.

The catalog in `data/catalog.json` is extracted from the verified master list. Repo ids, release asset URLs, and Kiwix URLs are copied, not rewritten.

## Windows quickstart

1. Install Python 3.11 or newer from [python.org](https://www.python.org/downloads/) and confirm `python --version` works in PowerShell.
2. Double-click `start.bat`. The app opens at http://127.0.0.1:8765.
3. Click **Choose Folder** and pick where downloads go: a local drive such as `D:\AI Archive`, or a NAS share such as `\\nas\share\AI Archive`. Nothing downloads, and nothing is written to disk, until you pick one. You can also set `AI_ARCHIVE_BASE` before starting.

If PowerShell blocks `start.ps1`, run `powershell -ExecutionPolicy Bypass -File .\start.ps1`.

On macOS or Linux, run `./start.sh`. It makes a `.venv` folder and installs the pinned packages from `requirements.lock`. To run it in Docker, see the comments at the top of `Dockerfile`, and publish the port on 127.0.0.1 only.

Before a gated download such as LTX-2.5, accept the license on Hugging Face, then either run `hf auth login` or paste a token in Settings. The token stays in memory only. It is not written to the archive state file, `custom_items.json`, or git.

## What you can do

- Queue a numbered pack, or queue single items. Filter by suite, tier, status, license, and search.
- Mark anything you already copied by hand as On NAS, so the queue skips it.
- Pause, resume, cancel, retry, and reorder the queue. Pause all and resume all.
- Set how many downloads run at once, and a global MB/s cap.
- Limit pulls to a clock window (for example 22:00 to 07:00) or override it.
- Check free space before a pack starts. The queue pauses when free space drops under the threshold you set.
- Add a Hugging Face repo, GitHub repo, or direct file URL. Inspect fetches the name, license, gated flag, size, and file list so you can grab a full snapshot or one GGUF. Custom repos are stored in `data/custom_items.json` and mirrored to `custom_items.json` in the archive folder, so they survive an app update.
- Check off manual installers (LM Studio, CUDA, drivers, Python, Git, CMake, 7-Zip, Visual Studio Build Tools).
- Generate and verify `SHA256SUMS` per folder.

Suite 3 keeps full safetensors. Community GGUF files of those decision models often drop the decision head. Suite 7 and the Wan / LTX / MiniMax / Hunyuan bundles keep text encoders and VAEs with the checkpoint.

Downloads resume: `hf download` continues a partial snapshot, git pulls an existing clone, and HTTP uses range resume (`curl -C -` or a Python range request).

State is stored in `_archive_state.json` inside the archive folder.

## Hierarchy, checksums, and updates

The catalog is a set of collapsible sections: open-weight models by maker, decision models, harnesses, companion files, knowledge bases, installers, and custom repos. Choosing a maker such as Qwen narrows the list to that maker's models and the encoders, VAEs, and companion files that belong with them. A GGUF from Unsloth, bartowski, or ggml-org is filed under the model maker. The quantizer name stays in the repo id, so search still finds it.

Each pack can be inspected for upstream SHA256 or Hugging Face LFS checksums, then compared with the file on disk. Settings lists gated packages with links to the Hugging Face token page and each model's license page. Check for Updates looks at the catalog feed and at new releases from the major model makers.

## Folder, categories, and one-click setup

Settings and the header **Choose Folder** button open a folder browser with search, breadcrumbs, free space, and new subfolders. **Native OS Picker** uses the macOS, Windows, or Linux folder dialog when a desktop session is available.

The catalog opens grouped by category, with counts, instead of a flat list of every file. Filter by Open-Weight Models, Harnesses & Runtimes, Interfaces & UIs, Configs & Files, Encoders & VAEs, Knowledge & Datasets, Installers & Tools, or Custom Repos.

The top prerequisite buttons install `hf`, `git`, `curl`, or Docker with the package manager on this computer and show the command plus live output. HF login opens a token box. The token stays in memory only.

## Add a repo

1. Click **Add Repo / Model**.
2. Paste `org/new-model`, a Hugging Face URL, a GitHub URL, or a direct file URL.
3. Click **Inspect / Fetch Metadata**.
4. Choose the full snapshot or one file, pick a suite and a pack (or create a pack), then **Save and queue**.
5. Edit or delete it later from the same panel. Built-in catalog rows are not editable.

## Feature parity

Compared with JDownloader 2, Aria2/Motrix, IDM, Steam, and LM Studio's model downloader, this app includes the controls that matter for a multi-TB archive: concurrency, a global speed cap, live throughput and ETA, queue reorder, pause all / resume all, exponential backoff, a download window, a free-space check, custom URLs, and checksums.

Plain file URLs can use aria2 to split one file across several connections (see Version 5). Hugging Face snapshots and git clones stay single streams, and one resumable stream is the default because it is safer on SMB. Browser capture, captcha solving, and Steam-style game patching are out of scope.

## Version 4

- **Auto-verify upstream checksums** after each download (on by default). The local SHA256 is compared with the Hugging Face LFS SHA256 or GitHub release digest. A mismatch is logged with the expected and actual hashes, the attempt is marked checksum-failed, and the item is re-queued up to the max checksum retries (default 2). When retries are exhausted the item fails with a Checksum mismatch badge and a failure notification.
- **Pinned revisions.** Each item can store a Hugging Face commit SHA, git commit SHA, or Docker image digest. `hf download` receives `--revision` when a pin is set. The resolved SHA is written to `_archive_state.json` when a download finishes. Check upstream drift flags an Upstream moved badge and does not overwrite the pin.
- **Air-gapped manifest.** Export Archive Manifest writes `ARCHIVE-MANIFEST.json` and `SHA256SUMS` in the archive folder (also downloaded in the browser). Offline Verify Mode reads that manifest from disk and checks every file size and SHA256 with no network calls.
- **Overnight alerts.** Desktop notifications (best-effort, no-op when headless) and an optional webhook URL fire when the queue finishes, an item fails for good, or free space auto-pauses the queue. The post-queue hook can be none, webhook_only, a custom command, or shutdown_when_done (only after the Queue tab arming checkbox is on). Send Test Notification checks the desktop and webhook path.
- **The custom command is locked by default.** To use it, add `"allow_post_queue_command": true` to `data/user_config.json` on this computer and restart the app. Settings then lets you set and enable it.
- **Batch import.** In Add Repo / Model, Batch Import accepts one Hugging Face repo id, GitHub URL, or direct URL per line, shows valid, duplicate, and invalid lines, then saves and queues the valid ones together.

The speed cap is exact for the built-in Python and curl HTTP downloads. Hugging Face, git and Docker downloads run at full speed, because stopping and restarting them to slow them down wasted work.

## Version 5

- **Second checksum check.** After our own SHA256 check passes on a Hugging Face download, the app also runs `hf cache verify` on the folder. If the two checks disagree, the row shows a Checks disagree badge and a notification fires. Turn it off in Settings with **Also run hf cache verify**. A missing `hf` CLI is shown as unavailable, never as a failure.
- **Release checksum files.** For GitHub release assets without an API digest, the app reads `SHA256SUMS`, `checksums.txt` or `<file>.sha256` from the same release and checks the file against it.
- **Safety labels.** Each row shows its file formats, a Pickle files warning for `.bin`, `.pt`, `.ckpt` and `.pkl` weights (these can run code when loaded), gated access, and Non-commercial or Custom license labels. The **Safety** filter narrows the catalog to one of these. After a download the labels come from the files on disk, not the catalog's guess. Queuing a pack with pickle files adds a warning.
- **Review upstream changes.** When an item's upstream has moved, **Review upstream changes** lists the files that were added, changed or removed and how much would be downloaded. **Download these changes** fetches only those files and moves the item to the new revision. Pinned items are never updated; unpin first.
- **Signed manifest.** Export Archive Manifest also writes `ARCHIVE-MANIFEST.json.sig` and `ARCHIVE-MANIFEST.pub`, signed with an Ed25519 key that stays in the app's data folder (`data/signing/`, never in the archive). Offline Verify Mode checks the signature too. To check an archive on another computer: `python -m app.signing "<archive folder>"`.
- **Mirror to a second drive.** In Integrity, pick a target folder and **Mirror now**. It copies every file in the manifest, skips files that already match, checks each copy's SHA256, and never deletes anything on the target. It refuses to start if the manifest signature does not match.
- **aria2 engine.** Choose aria2 in Settings for plain file URLs, with 1 to 16 connections per file. If `aria2c` is not installed, that download falls back to the built-in Python downloader and says so in the log. The prerequisites bar can install aria2.
- **License report.** Integrity has **Download License Report**: a CSV of each item's license, license type, gated access and pickle risk, for the items in your archive or the whole catalog.
- **Upstream change alerts.** Every 24 hours by default, the app checks the upstream of each pinned or archived item and sends one desktop and webhook alert when it moves, naming the items. The same change never alerts twice. Change the interval, or set 0 to turn it off, in Settings with **Check upstream for changes every**. Integrity shows the last and next check and has **Check now**. The check never downloads anything.
- **Agent access over MCP.** `app/mcp_server.py` lets an AI agent such as Claude Desktop list and look up what is in the archive. It cannot delete anything or change settings. Add it to the agent's MCP config:

```json
{
  "mcpServers": {
    "offline-ai-archive": {
      "command": "python",
      "args": ["-m", "app.mcp_server", "--archive", "D:\\AI Archive"],
      "cwd": "C:\\path\\to\\ai-archive-downloader"
    }
  }
}
```

  Queueing is off by default. Turn on **Let AI agents queue downloads** in Settings and the `queue_items` tool can add up to 20 catalog items at a time to the queue, with the app running. The app then writes a separate agent token to `data/agent_token.json`, readable only by your user. That token opens the queue endpoint and nothing else, and the MCP server only sends it to `127.0.0.1`, `localhost` or `[::1]`. The usual free-space check still applies. Turning the switch off, or quitting the app, deletes the token. Each item's log says when an agent queued it, and an imported backup can never turn the switch on.
- **Dependency checks.** Dependabot keeps the GitHub Actions current. Every Monday the Dependencies workflow audits `requirements.lock` for known vulnerabilities and lists packages with newer releases, with a refreshed lock file attached to the run. CI fails if `requirements.lock` and `requirements.txt` drift apart.

## Security

The app has no login, so it only answers its own page:

- It accepts requests only for `127.0.0.1`, `localhost` or `[::1]`. This blocks DNS rebinding, where another site points its own name at your computer. To reach it under another name, list it in `AI_ARCHIVE_ALLOWED_HOSTS` (comma separated).
- Every `/api/` call needs the `X-Archive-Token` header. The token is new on every launch and is put into the page that the app serves. Set `AI_ARCHIVE_TOKEN` to use a fixed one for scripts.
- Imported backups go through the same checks as items you add by hand, and anything unsafe is skipped and listed in the import result.
- "Open folder" shows a file in Explorer or Finder. It never runs a file.

## License

MIT. See `LICENSE`. Each model, dataset and tool in the catalog keeps its own license, shown on its row, and some are gated or non-commercial.

## Tests

```powershell
python -m pip install -r requirements-dev.txt
python -m playwright install chromium
python -m pytest
python -m pip install ruff
ruff check .
```

GitHub Actions runs the same lint and tests on Windows and Ubuntu with Python 3.11 and 3.13, runs the browser tests, and checks the pinned packages with `pip-audit`. After changing `requirements.txt`, rebuild the lock with `uv pip compile --universal --generate-hashes --python-version 3.11 -o requirements.lock requirements.txt`.

## Layout of the archive folder

```
<your archive folder>\
  01-llms\
  02-coding-security\
  03-decision-jev\
  04-ocr-vision\
  05-rag-embeddings\
  06-speech-music\
  07-image\
  08-video\
  09-runtimes\
  10-glue\
  custom_items.json
  _archive_state.json
  SHA256SUMS-INDEX.txt
```
