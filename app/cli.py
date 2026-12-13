"""Command line entry point: `offline-ai-archive`.

    offline-ai-archive                 start the app and open it in the browser
    offline-ai-archive --no-browser    start without opening a browser
    offline-ai-archive mcp             run the MCP server on stdin and stdout
    offline-ai-archive verify PATH     check an archive's manifest offline
    offline-ai-archive --version

The app only listens on this computer (127.0.0.1) unless --allow-network is given or
AI_ARCHIVE_ALLOW_NETWORK=1 is set, because anyone who can reach the port can drive it.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from app import __version__

LOOPBACK = {"127.0.0.1", "localhost", "::1", "[::1]"}


class CliError(Exception):
    pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="offline-ai-archive", description="Offline AI Archive: build and keep an offline AI archive.")
    parser.add_argument("--version", action="version", version=f"offline-ai-archive {__version__}")
    parser.add_argument("--host", default=os.environ.get("AI_ARCHIVE_HOST", "127.0.0.1"), help="Address to listen on (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("AI_ARCHIVE_PORT", "8765")), help="Port to listen on (default 8765)")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the app in a browser")
    parser.add_argument("--data-dir", help="Folder for settings, keys and state (default: a per-user folder)")
    parser.add_argument("--allow-network", action="store_true", help="Allow listening on a non-loopback address")
    sub = parser.add_subparsers(dest="command")
    mcp = sub.add_parser("mcp", help="Run the MCP server on stdin and stdout")
    mcp.add_argument("--archive", help="The archive folder. Defaults to the folder chosen in the app.")
    mcp.add_argument("--catalog", help="Path to catalog.json")
    verify = sub.add_parser("verify", help="Check an archive's ARCHIVE-MANIFEST.json offline")
    verify.add_argument("path", help="The archive folder")
    verify.add_argument("--quiet", action="store_true", help="Print only the summary")
    return parser


def check_host(host: str, allow_network: bool, env: dict | None = None) -> str:
    env = os.environ if env is None else env
    host = (host or "").strip()
    if host.lower() in LOOPBACK:
        return host
    if allow_network or env.get("AI_ARCHIVE_ALLOW_NETWORK") == "1":
        return host
    raise CliError(
        f"Refusing to listen on {host}. The app should only be reachable from this computer. "
        "Use --allow-network (or AI_ARCHIVE_ALLOW_NETWORK=1) only behind a firewall or reverse proxy you control."
    )


def _data_dir(value: str | None) -> Path:
    from app.config import default_data_dir

    path = Path(value).expanduser() if value else default_data_dir()
    path.mkdir(parents=True, exist_ok=True)
    return path


def network_warning(host: str, data_dir: Path) -> str | None:
    """A warning when the app listens beyond this computer while team mode is off."""
    from app.team import bind_allowed, team_enabled_on_disk

    if bind_allowed(host, team_enabled_on_disk(data_dir)):
        return None
    return (
        f"Warning: listening on {host} with team mode off. Anyone who can reach this port "
        "has full control of the archive. Turn on team mode in "
        "Settings, then restart, so every person signs in with their own role."
    )


def run_server(args) -> int:
    host = check_host(args.host, args.allow_network)
    data_dir = _data_dir(args.data_dir)
    warning = network_warning(host, data_dir)
    if warning:
        print(warning, file=sys.stderr)
    os.environ["AI_ARCHIVE_DATA_DIR"] = str(data_dir)
    os.environ["AI_ARCHIVE_HOST"] = host
    os.environ["AI_ARCHIVE_PORT"] = str(args.port)
    os.environ["AI_ARCHIVE_OPEN_BROWSER"] = "0" if args.no_browser else "1"
    os.environ["AI_ARCHIVE_NO_DEFAULT_APP"] = "1"  # build the app once, here
    import uvicorn

    from app.config import AppConfig
    from app.main import create_app

    app = create_app(AppConfig.from_env())
    print(f"Offline AI Archive {__version__} at http://{'127.0.0.1' if host in {'0.0.0.0', '::'} else host}:{args.port}")  # noqa: S104
    print(f"Settings and keys: {data_dir}")
    uvicorn.run(app, host=host, port=args.port, log_level="info")
    return 0


def run_mcp(args) -> int:
    from app.mcp_server import main as mcp_main

    data_dir = _data_dir(args.data_dir)
    argv = ["--data-dir", str(data_dir)]
    if args.catalog:  # otherwise the MCP server picks the same catalog the app uses
        argv += ["--catalog", str(Path(args.catalog))]
    if args.archive:
        argv += ["--archive", args.archive]
    return mcp_main(argv)


def run_verify(args) -> int:
    from app.manifest import verify_manifest

    try:
        result = verify_manifest(args.path)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    summary = {key: result[key] for key in ("ok", "checked", "passed", "missing", "mismatch")}
    if args.quiet:
        print(json.dumps(summary))
    else:
        for row in result["files"]:
            if row["status"] != "pass":
                print(f"{row['status'].upper():9} {row['path']}")
        print(json.dumps(summary, indent=2))
    return 0 if result["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "mcp":
            return run_mcp(args)
        if args.command == "verify":
            return run_verify(args)
        return run_server(args)
    except CliError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
