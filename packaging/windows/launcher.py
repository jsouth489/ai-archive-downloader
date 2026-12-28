"""Entry point for the Windows build.

OfflineAIArchive.exe has no console window: a double-click opens the desktop window and writes its log
to the data folder. Closing that window ends the whole app. offline-ai-archive.exe, beside it, is the
same app for a terminal or a script.
"""

import sys

from app.desktop import run

if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:]))
