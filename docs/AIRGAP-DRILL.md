# Air-gap NAS drill

Use this drill on a computer that has only the archive drive or NAS share, with the network off.

## Command

```
offline-ai-archive drill --archive "<archive folder>" --offline
```

From a source folder:

```
python -m app drill --archive "<archive folder>" --offline
```

The drill runs the same local checks as `smoke --offline`, including a real GGUF load when llama.cpp or Ollama is installed. It writes `drill-report.json` and `drill-checklist.txt` in the app data folder. It opens no network connection.

`--json` prints the full result.

## Checklist

1. Copy or mount the archive on the offline computer or NAS share.
2. Disconnect the network, or leave the NAS share as the only disk.
3. Run the drill command above.
4. Confirm every smoke check is PASS, including the GGUF load.
5. Run `offline-ai-archive verify "<archive folder>"`.
6. Keep `drill-report.json` with the archive.

The Verify and prove page has the same drill as **Run air-gap drill**.
