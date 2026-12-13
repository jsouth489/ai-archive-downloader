"""Entry point for the Windows build: the same as the offline-ai-archive command."""

from app.cli import main

if __name__ == "__main__":
    import sys

    # A double-click starts the tray icon, which falls back to the plain app when it cannot show one.
    raise SystemExit(main(sys.argv[1:] or ["tray"]))
