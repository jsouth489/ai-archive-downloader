"""Command line entry point: `offline-ai-archive`.

    offline-ai-archive                 start the app in a desktop window
    offline-ai-archive --browser       start the app and open it in the browser
    offline-ai-archive --no-browser    start without opening a window or a browser
    offline-ai-archive --no-window     same as --no-browser
    offline-ai-archive mcp             run the MCP server on stdin and stdout
    offline-ai-archive verify PATH     check an archive's manifest offline
    offline-ai-archive update          check every archived repo, download newer files, then exit
    offline-ai-archive sync            download everything queued, then exit (no browser, no listener)
    offline-ai-archive tray            start with a tray icon (needs pystray and Pillow; otherwise the same as no command)
    offline-ai-archive --version

The app only listens on this computer (127.0.0.1) unless --allow-network is given or
AI_ARCHIVE_ALLOW_NETWORK=1 is set, because anyone who can reach the port can drive it.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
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
    parser.add_argument("--browser", action="store_true", help="Open the app in a web browser instead of a desktop window")
    parser.add_argument("--no-browser", action="store_true", help="Do not open a desktop window or a browser")
    parser.add_argument("--no-window", action="store_true", help="Do not open a desktop window or a browser")
    parser.add_argument("--data-dir", help="Folder for settings, keys and state (default: a per-user folder)")
    parser.add_argument("--allow-network", action="store_true", help="Allow listening on a non-loopback address")
    sub = parser.add_subparsers(dest="command")
    mcp = sub.add_parser("mcp", help="Run the MCP server on stdin and stdout")
    mcp.add_argument("--archive", help="The archive folder. Defaults to the folder chosen in the app.")
    mcp.add_argument("--catalog", help="Path to catalog.json")
    verify = sub.add_parser("verify", help="Check an archive's ARCHIVE-MANIFEST.json offline")
    verify.add_argument("path", help="The archive folder")
    verify.add_argument("--quiet", action="store_true", help="Print only the summary")
    smoke = sub.add_parser("smoke", help="Run the offline smoke checks before the air-gap drill")
    smoke.add_argument("--archive", required=True, help="The archive folder (a UNC path is fine)")
    smoke.add_argument("--offline", action="store_true", help="Run local checks only (the only mode; kept so the drill command reads plainly)")
    smoke.add_argument("--report", action="store_true", help="Also write smoke-report.json in the app data folder")
    smoke.add_argument("--json", action="store_true", help="Print the full result as JSON")
    drill = sub.add_parser("drill", help="Run the air-gap drill: smoke --offline with a GGUF load, then save the report")
    drill.add_argument("--archive", required=True, help="The archive folder (a UNC path is fine)")
    drill.add_argument("--offline", action="store_true", help="Run local checks only (the only mode; kept so the drill command reads plainly)")
    drill.add_argument("--json", action="store_true", help="Print the full result as JSON")
    recipe = sub.add_parser("recipe", help="List or plan a curated drive recipe")
    recipe_sub = recipe.add_subparsers(dest="recipe_command", required=True)
    recipe_sub.add_parser("list", help="Show the 256 GB, 1 TB and 4 TB drive recipes")
    recipe_plan = recipe_sub.add_parser("plan", help="Plan one drive recipe against the catalog")
    recipe_plan.add_argument("recipe_id", help="essentials-256, balanced-1tb, or workstation-4tb")
    recipe_plan.add_argument("--json", action="store_true", help="Print the full plan as JSON")
    licenses = sub.add_parser("licenses", help="Write a Markdown or JSON license summary for archived models")
    licenses.add_argument("--archive", help="The archive folder. Defaults to the folder chosen in the app.")
    licenses.add_argument("--scope", choices=("archive", "all"), default="archive", help="Archive items or the whole catalog")
    licenses.add_argument("--json", action="store_true", help="Print JSON instead of Markdown")
    licenses.add_argument("--out", help="Write the summary to this file instead of stdout")
    update = sub.add_parser(
        "update",
        help="Check every archived repo and download newer files, then exit",
        description="Check every archived repo, queue the files that changed, run the queue until it is empty, then exit. "
        "Anything already waiting in the queue downloads too. Exit codes: 0 done, 1 a repo could not be checked or a download failed, "
        "2 no archive folder, 3 stopped early or held back for space, 4 another copy of the app holds the archive.",
    )
    update.add_argument("--archive", help="The archive folder (a UNC path is fine). Defaults to the folder chosen in the app.")
    update.add_argument("--check-only", action="store_true", help="Report newer revisions without downloading")
    update.add_argument("--ignore-space", action="store_true", help="Queue updates even when they may not fit on the drive")
    update.add_argument("--max-hours", type=float, help="Stop after this many hours. Anything unfinished stays queued.")
    update.add_argument("--json", action="store_true", help="Print the full result as JSON")
    tray = sub.add_parser("tray", help="Start the app with a tray icon: Open, Pause queue, Quit")
    tray.add_argument("--check", action="store_true", help="Only say whether the tray icon packages are installed")
    from app.sync import SCHEDULE_HELP

    sync = sub.add_parser(
        "sync",
        help="Download everything queued, then exit. Opens no browser and no network listener.",
        description="Run the download queue until nothing is left, then exit.",
        epilog=SCHEDULE_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sync.add_argument("--archive", help="The archive folder (a UNC path is fine). Defaults to the folder chosen in the app.")
    sync.add_argument("--no-download", action="store_true", help="Print the queue status and exit without downloading")
    sync.add_argument("--export-manifest", action="store_true", help="Export and sign the archive manifest once the queue drains")
    sync.add_argument("--max-hours", type=float, help="Stop after this many hours. Anything unfinished stays queued.")
    return parser


def check_host(host: str, allow_network: bool, env: dict | None = None) -> str:
    env = os.environ if env is None else env
    host = (host or "").strip()
    if host.lower() in LOOPBACK:
        return host
    if allow_network or env.get("AI_ARCHIVE_ALLOW_NETWORK") == "1":
        return host
    if str(env.get("AI_ARCHIVE_TRUSTED_CLIENTS", "")).strip():
        return host  # a container: it listens on every address but answers only the listed callers
    raise CliError(
        f"Refusing to listen on {host}. The app should only be reachable from this computer. "
        "Use --allow-network (or AI_ARCHIVE_ALLOW_NETWORK=1) only behind a firewall or reverse proxy you control."
    )


def _data_dir(value: str | None) -> Path:
    from app.config import default_data_dir

    path = Path(value).expanduser() if value else default_data_dir()
    path.mkdir(parents=True, exist_ok=True)
    return path


def network_warning(host: str, data_dir: Path, allow_network: bool = True) -> str | None:
    """A warning when the app listens beyond this computer while team mode is off."""
    from app.team import bind_allowed, team_enabled_on_disk

    if not allow_network:
        return None  # the guard answers only this computer and the trusted callers
    if bind_allowed(host, team_enabled_on_disk(data_dir)):
        return None
    return (
        f"Warning: listening on {host} with team mode off. Anyone who can reach this port "
        "has full control of the archive. Turn on team mode in "
        "Settings, then restart, so every person signs in with their own role."
    )


def already_running(host: str, port: int, show_ui: bool, prefer_browser: bool = False) -> bool:
    """True when this same version already runs here, after showing it. A clash with anything else is an error."""
    from app.agent_access import local_url
    from app.desktop import port_owner
    from app.window import open_in_browser, request_show

    owner, version = port_owner(host, port)
    if owner == "free":
        return False
    url = local_url(host, port)
    if owner == "other":
        raise CliError(
            f"Something else on this computer already uses port {port}, so Offline AI Archive did not start. "
            f"Close that program, or pick another port: offline-ai-archive --port {port + 1}"
        )
    if version != __version__:
        raise CliError(
            f"Another version of Offline AI Archive ({version or '9.0.1 or older'}) is still running at {url}, so version {__version__} did not start. "
            "Quit the running one first (Quit on its tray or menu bar icon, or close its window), then start the app again."
        )
    print(f"Offline AI Archive {version} is already running at {url}")
    if show_ui:
        shown = False if prefer_browser else request_show(host, port)
        if not shown:
            open_in_browser(url)
    return True


def run_server(args) -> int:
    from app.agent_access import local_url
    from app.window import open_in_browser, run_window, ui_mode

    host = check_host(args.host, args.allow_network)
    mode = ui_mode(args)
    if already_running(host, args.port, mode != "none", prefer_browser=mode == "browser"):
        return 0
    from app.desktop import hold_instance_mutex

    hold_instance_mutex()
    data_dir = _data_dir(args.data_dir)
    allow_network = bool(args.allow_network or os.environ.get("AI_ARCHIVE_ALLOW_NETWORK") == "1")
    if allow_network:
        os.environ["AI_ARCHIVE_ALLOW_NETWORK"] = "1"
    warning = network_warning(host, data_dir, allow_network)
    if warning:
        print(warning, file=sys.stderr)
    os.environ["AI_ARCHIVE_DATA_DIR"] = str(data_dir)
    os.environ["AI_ARCHIVE_HOST"] = host
    os.environ["AI_ARCHIVE_PORT"] = str(args.port)
    os.environ["AI_ARCHIVE_OPEN_BROWSER"] = "1" if mode == "browser" else "0"
    os.environ["AI_ARCHIVE_NO_DEFAULT_APP"] = "1"  # build the app once, here
    import uvicorn

    from app.config import AppConfig
    from app.main import create_app

    app = create_app(AppConfig.from_env())
    url = local_url(host, args.port)
    print(f"Offline AI Archive {__version__} at {url}")
    print(f"Settings and keys: {data_dir}")
    if mode == "window":
        tray_icon = _start_tray_icon(app, host, args.port)
        if run_window(app, host, args.port, url, tray_icon=tray_icon):
            return 0
        print("The desktop window could not start, so the app is opening in the browser.", file=sys.stderr)
        open_in_browser(url)
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=args.port, log_level="info"))
    app.state.uvicorn_server = server
    server.run()
    from app.window import shutdown_runtime

    shutdown_runtime(timeout=3.0, force=mode != "none", destroy_window=False)
    return 0


def _start_tray_icon(app, host: str, port: int):
    """Show a tray icon beside the desktop window when the tray packages are installed."""
    from app.tray import TrayApp, headless, load_pystray
    from app.window import attach_tray, focus_window, open_in_browser, shutdown_from_tray

    if headless():
        return None
    libs = load_pystray()
    if libs is None:
        return None
    pystray, image_module, draw_module = libs
    tray = TrayApp(app, host, port, server_factory=lambda _app: _WindowServer())
    tray.open = lambda *_args: focus_window() or open_in_browser(tray.url)
    tray.quit = lambda icon=None, *_args: shutdown_from_tray() or (icon.stop() if icon is not None else None)

    def run_icon():
        from app.tray import _icon_image

        menu = pystray.Menu(
            pystray.MenuItem("Open", tray.open, default=True),
            pystray.MenuItem("Open in browser", lambda *_args: open_in_browser(tray.url)),
            pystray.MenuItem("Pause queue", tray.pause),
            pystray.MenuItem("Quit", lambda icon, *_args: tray.quit(icon)),
        )
        icon = pystray.Icon("offline-ai-archive", _icon_image(image_module, draw_module), "Offline AI Archive", menu)
        attach_tray(icon)
        icon.run()

    threading.Thread(target=run_icon, name="archive-tray", daemon=True).start()
    return True


class _WindowServer:
    """TrayApp expects a server object; the desktop window owns the real uvicorn server."""

    should_exit = False

    def run(self) -> None:
        return None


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


def run_smoke_command(args) -> int:
    from app.smoke import run_smoke, summary_lines

    try:
        result = run_smoke(args.archive, _data_dir(args.data_dir) if args.report else None)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2) if args.json else "\n".join(summary_lines(result)))
    return 0 if result["ok"] else 1


def _load_catalog_items():
    from app.catalog import Catalog
    from app.config import shipped_catalog

    catalog = Catalog.load(shipped_catalog())
    return catalog.all_items([]), catalog.data.get("suites") or []


def run_recipe_command(args) -> int:
    from app.drive_recipes import get_recipe, list_recipes, plan_recipe

    items, suites = _load_catalog_items()
    if args.recipe_command == "list":
        rows = list_recipes(items, {}, suites)
        if getattr(args, "json", False):
            print(json.dumps({"recipes": rows}, indent=2))
            return 0
        for row in rows:
            print(f"{row['id']}: {row['title']} ({row['drive_gb']:g} GB drive, {row['total_gb']:g} GB, {row['model_count']} models, fit {row['hardware_fit']})")
        return 0
    recipe = get_recipe(args.recipe_id)
    if recipe is None:
        print("Unknown drive recipe. Use essentials-256, balanced-1tb, or workstation-4tb.", file=sys.stderr)
        return 2
    planned = plan_recipe(recipe, items, {}, suites)
    print(json.dumps(planned, indent=2) if args.json else planned["summary"])
    return 0


def run_licenses_command(args) -> int:
    from app.catalog import Catalog
    from app.config import AppConfig, shipped_catalog
    from app.license_summary import license_summary, to_json, to_markdown
    from app.state import STATE_NAME
    from app.util import read_json

    data_dir = _data_dir(args.data_dir)
    os.environ["AI_ARCHIVE_DATA_DIR"] = str(data_dir)
    archive = args.archive
    if not archive:
        config = AppConfig.from_env()
        if not config.base_dir_chosen:
            print("No archive folder is set. Pass --archive or choose a folder in the app first.", file=sys.stderr)
            return 2
        archive = config.base_dir
    catalog = Catalog.load(shipped_catalog())
    state = read_json(Path(archive) / STATE_NAME) or {}
    records = state.get("items") or {}
    summary = license_summary(catalog.all_items([]), records, args.scope)
    text = to_json(summary) if args.json else to_markdown(summary)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"Wrote {args.out}")
    else:
        print(text, end="" if text.endswith("\n") else "\n")
    return 0


def run_drill_command(args) -> int:
    from app.drill import run_drill
    from app.editions import Edition, LicenseError, require_feature

    data_dir = _data_dir(args.data_dir)
    try:
        require_feature(Edition.load(data_dir), "airgap_drill_automation")
    except LicenseError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    try:
        result = run_drill(args.archive, data_dir)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print("\n".join(result.get("checklist") or []))
        print()
        print("\n".join(result.get("summary") or []))
        if result.get("report"):
            print(f"Saved {result['report']}")
    return 0 if result["ok"] else 1


def _archive_config(args):
    """The config for a command that works on the archive and then exits, or None after saying why not."""
    import dataclasses

    data_dir = _data_dir(args.data_dir)
    os.environ["AI_ARCHIVE_DATA_DIR"] = str(data_dir)
    os.environ["AI_ARCHIVE_NO_DEFAULT_APP"] = "1"
    os.environ["AI_ARCHIVE_AUTOSTART"] = "0"
    if args.archive:
        os.environ["AI_ARCHIVE_BASE"] = args.archive
    from app.config import AppConfig

    config = AppConfig.from_env()
    if not config.base_dir_chosen:
        print("No archive folder is set. Pass --archive or choose a folder in the app first.", file=sys.stderr)
        return None
    if not Path(config.base_dir).is_dir():
        print(f"The archive folder is not reachable: {config.base_dir}", file=sys.stderr)
        return None
    return dataclasses.replace(config, lock_kind="sync")


def run_update_command(args) -> int:
    config = _archive_config(args)
    return 2 if config is None else update_with_config(config, args)


def update_with_config(config, args, sleep=time.sleep) -> int:
    from app.main import create_app
    from app.sync import run_sync

    app = create_app(config)
    try:
        if not app.state.state.writable:
            print(app.state.state.warning or app.state.state.archive_lock.message(), file=sys.stderr)
            return 4
        result = app.state.repo_refresh.run_now(download=not args.check_only, confirm_space=args.ignore_space)
        code, report = 0, None
        if not args.check_only and result.get("status") in {"done", "done_with_errors"}:
            if not args.json:
                print(result.get("message") or "", flush=True)
            max_seconds = args.max_hours * 3600 if args.max_hours else None
            code, report = run_sync(app, max_seconds=max_seconds, sleep=sleep)
    finally:
        app.state.queue.shutdown()
        app.state.llama_serve.shutdown()
    held = result.get("held_for_space") or []
    if args.json:
        print(json.dumps({**result, "sync": report}, indent=2))
    elif report is None:
        print(result.get("message") or result.get("status"))
    else:
        print(f"Downloaded {len(report['completed'])} item(s). {len(report['failed'])} failed.")
    for row in result.get("errors") or []:
        print(f"Could not check {row['path']}: {row['message']}", file=sys.stderr)
    if held:
        print(f"Held back for space: {', '.join(held)}. Free some space, or run it again with --ignore-space.", file=sys.stderr)
    if report and report["stopped"]:
        print(report["stopped"], file=sys.stderr)
    if result.get("status") not in {"done", "done_with_errors"} or result.get("failed") or code == 1:
        return 1
    return 3 if held or code == 3 else 0


def run_sync_command(args) -> int:
    config = _archive_config(args)
    return 2 if config is None else sync_with_config(config, args)


def sync_with_config(config, args) -> int:
    from app.main import create_app
    from app.sync import run_sync

    app = create_app(config)
    if not args.no_download and not app.state.state.writable:
        reason = app.state.state.warning or app.state.state.archive_lock.message()
        app.state.queue.shutdown()
        print(reason, file=sys.stderr)
        return 4
    max_seconds = args.max_hours * 3600 if args.max_hours else None
    try:
        code, report = run_sync(app, no_download=args.no_download, export_manifest=args.export_manifest, max_seconds=max_seconds)
    finally:
        app.state.queue.shutdown()
    print(json.dumps(report, indent=2))
    if report.get("stopped"):
        print(report["stopped"], file=sys.stderr)
    return code


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "mcp":
            return run_mcp(args)
        if args.command == "verify":
            return run_verify(args)
        if args.command == "sync":
            return run_sync_command(args)
        if args.command == "smoke":
            return run_smoke_command(args)
        if args.command == "drill":
            return run_drill_command(args)
        if args.command == "recipe":
            return run_recipe_command(args)
        if args.command == "licenses":
            return run_licenses_command(args)
        if args.command == "update":
            return run_update_command(args)
        if args.command == "tray":
            from app.tray import run_tray

            return run_tray(args)
        return run_server(args)
    except CliError as exc:
        print(str(exc), file=sys.stderr)
        if args.command == "tray":  # started from an icon, so there may be no terminal to read
            from app.desktop import alert

            alert(str(exc))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
