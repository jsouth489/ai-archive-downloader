"""Entry point for the Windows build: the same as the offline-ai-archive command."""

from app.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
