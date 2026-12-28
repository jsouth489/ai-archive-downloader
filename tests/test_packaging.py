"""Installed-package layout, per-user data folders, and the offline-ai-archive command."""

import re
import tomllib
from pathlib import Path

import pytest

from app import __version__, cli
from app import config as cfg
from app.config import ROOT


def test_source_checkout_uses_repo_folders(monkeypatch):
    monkeypatch.delenv("AI_ARCHIVE_DATA_DIR", raising=False)
    assert cfg.is_source_checkout()
    assert cfg.static_dir() == ROOT / "static"
    assert cfg.shipped_catalog() == ROOT / "data" / "catalog.json"
    assert cfg.default_data_dir(env={}) == ROOT / "data"


def _installed(tmp_path):
    site = tmp_path / "site"
    package = site / "app"
    (package / "webui").mkdir(parents=True)
    (package / "webui" / "index.html").write_text("<html></html>", encoding="utf-8")
    (package / "shipped").mkdir()
    (package / "shipped" / "catalog.json").write_text('{"version": "2026-12-12"}', encoding="utf-8")
    return site, package


def test_installed_layout_finds_packaged_ui_and_catalog(tmp_path):
    site, package = _installed(tmp_path)
    assert not cfg.is_source_checkout(site)
    assert cfg.static_dir(site, package) == package / "webui"
    assert cfg.shipped_catalog(site, package) == package / "shipped" / "catalog.json"


def test_installed_data_dir_is_per_user(tmp_path, monkeypatch):
    site, _ = _installed(tmp_path)
    home = tmp_path / "home"
    monkeypatch.setattr(cfg.Path, "home", staticmethod(lambda: home))
    data = cfg.default_data_dir(env={}, root=site)
    assert "site" not in data.parts
    assert cfg.default_data_dir(env={"AI_ARCHIVE_DATA_DIR": str(tmp_path / "x")}, root=site) == tmp_path / "x"


@pytest.mark.parametrize(
    ("platform", "env", "expected"),
    [
        ("win32", {"APPDATA": "C:/Users/a/AppData/Roaming"}, Path("C:/Users/a/AppData/Roaming") / "Offline AI Archive"),
        ("darwin", {}, Path("/h") / "Library" / "Application Support" / "Offline AI Archive"),
        ("linux", {"XDG_DATA_HOME": "/xdg"}, Path("/xdg") / "offline-ai-archive"),
        ("linux", {}, Path("/h") / ".local" / "share" / "offline-ai-archive"),
    ],
)
def test_user_data_dir_per_platform(platform, env, expected):
    assert cfg.user_data_dir(platform, env, Path("/h")) == expected


def test_old_catalog_in_data_folder_never_hides_a_newer_shipped_one(tmp_path):
    shipped = tmp_path / "shipped.json"
    shipped.write_text('{"version": "2026-12-12"}', encoding="utf-8")
    data = tmp_path / "data"
    data.mkdir()
    assert cfg.resolve_catalog(data, env={}, shipped=shipped) == shipped
    (data / "catalog.json").write_text('{"version": "2026-11-01"}', encoding="utf-8")
    assert cfg.resolve_catalog(data, env={}, shipped=shipped) == shipped
    (data / "catalog.json").write_text('{"version": "2026-12-20"}', encoding="utf-8")
    assert cfg.resolve_catalog(data, env={}, shipped=shipped) == data / "catalog.json"
    assert cfg.resolve_catalog(data, env={"AI_ARCHIVE_CATALOG": "/c.json"}, shipped=shipped) == Path("/c.json")


def test_cli_refuses_network_hosts_unless_allowed():
    assert cli.check_host("127.0.0.1", False, env={}) == "127.0.0.1"
    assert cli.check_host("localhost", False, env={}) == "localhost"
    with pytest.raises(cli.CliError):
        cli.check_host("0.0.0.0", False, env={})  # noqa: S104
    assert cli.check_host("0.0.0.0", True, env={}) == "0.0.0.0"  # noqa: S104
    assert cli.check_host("192.168.1.5", False, env={"AI_ARCHIVE_ALLOW_NETWORK": "1"}) == "192.168.1.5"


def test_cli_main_returns_2_on_network_host_without_starting(capsys):
    assert cli.main(["--host", "0.0.0.0"]) == 2  # noqa: S104
    assert "Refusing" in capsys.readouterr().err


def test_cli_parser():
    args = cli.build_parser().parse_args(["--port", "9000", "--no-browser"])
    assert args.port == 9000 and args.no_browser and args.command is None
    args = cli.build_parser().parse_args(["--data-dir", "/d", "mcp", "--archive", "/a"])
    assert args.command == "mcp" and args.archive == "/a" and args.data_dir == "/d"
    args = cli.build_parser().parse_args(["verify", "/a", "--quiet"])
    assert args.command == "verify" and args.quiet


def test_cli_version(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"])
    assert exit_info.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_cli_verify_missing_manifest(tmp_path, capsys):
    assert cli.main(["verify", str(tmp_path)]) == 2
    assert "ARCHIVE-MANIFEST.json" in capsys.readouterr().err


def test_cli_verify_passes_on_a_good_manifest(tmp_path, capsys):
    import hashlib
    import json

    (tmp_path / "f.bin").write_bytes(b"abc")
    digest = hashlib.sha256(b"abc").hexdigest()
    manifest = {"items": [{"id": "x", "files": [{"path": "f.bin", "sha256": digest, "size": 3}]}]}
    (tmp_path / "ARCHIVE-MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert cli.main(["verify", str(tmp_path), "--quiet"]) == 0
    assert '"ok": true' in capsys.readouterr().out


def test_pyproject_packages_every_python_folder_and_the_ui():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    setuptools = data["tool"]["setuptools"]
    packages = set(setuptools["packages"])
    for folder in (ROOT / "app").rglob("*.py"):
        rel = folder.parent.relative_to(ROOT)
        if "__pycache__" in rel.parts:
            continue
        assert ".".join(rel.parts) in packages, f"add {'.'.join(rel.parts)} to [tool.setuptools] packages"
    assert setuptools["package-dir"]["app.webui"] == "static"
    assert setuptools["package-dir"]["app.shipped"] == "data"
    assert setuptools["package-data"]["app.shipped"] == ["catalog.json"]
    assert data["project"]["scripts"]["offline-ai-archive"] == "app.cli:main"


def test_dockerfile_has_health_check_and_keeps_catalog_out_of_the_volume():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "HEALTHCHECK" in text and "/api/health" in text
    assert "app/shipped/catalog.json" in text
    assert not re.search(r"COPY data/catalog.json \./data/", text)


def test_release_workflow_signs_only_with_secrets():
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "WINDOWS_CERT_PFX" in text and "WINDOWS_CERT_PASSWORD" in text
    assert "HAS_CERT == 'true'" in text
    assert "AZURE_CLIENT_SECRET" in text and "azure/artifact-signing-action@v2" in text
    assert "HAS_AZURE == 'true'" in text
    assert "contents: write" in text and "packages: write" in text
    docs = (ROOT / "docs" / "WINDOWS-SIGNING.md").read_text(encoding="utf-8")
    assert "WINDOWS_CERT_PFX" in docs and "AZURE_CERT_PROFILE" in docs
    assert "verify.ps1" in docs
    assert "\u2014" not in docs and "\u2013" not in docs
    mac = (ROOT / "docs" / "MACOS-SIGNING.md").read_text(encoding="utf-8")
    assert "MACOS_CERTIFICATE_P12" in mac and "APPLE_API_KEY" in mac
    assert "verify.ps1" in text


def test_release_ships_the_mac_install_script_and_a_startable_app_bundle():
    """The release bundle finds Python 3.11 or newer. The Mac's own python3 is too old to start the app."""
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    launcher = (ROOT / "packaging" / "macos" / "release-launcher.sh").read_text(encoding="utf-8")
    assert "cp packaging/macos/install-macos.sh dist/" in text
    assert "\n  macos:" in text
    assert "OfflineAIArchive-macos-" in text
    assert "packaging/macos/release-launcher.sh" in text
    assert "/usr/bin/python3 -m pip" not in text
    assert "sys.version_info >= (3, 11)" in launcher
    assert "offline-ai-archive" in launcher


def test_the_windows_app_has_no_console_window_and_a_command_beside_it():
    spec = (ROOT / "packaging" / "windows" / "offline-ai-archive.spec").read_text(encoding="utf-8")
    assert 'program("OfflineAIArchive", console=not HAS_TRAY)' in spec
    assert 'program("offline-ai-archive", console=True)' in spec
    assert "pystray._win32" in spec
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    windows = release[release.index("\n  windows:"):release.index("\n  docker:")]
    install = next(line for line in windows.splitlines() if "pip install pyinstaller" in line)
    script = (ROOT / "packaging" / "macos" / "install-macos.sh").read_text(encoding="utf-8")
    for package in ("pywebview>=5.0", "pystray>=0.19,<1", "Pillow>=10,<13"):  # the same pins on both systems
        assert f'"{package}"' in install and f'"{package}"' in script
    assert "webview.platforms.winforms" in spec and "clr_loader" in spec
    assert "app.ico" in spec
    assert 'collect_all("huggingface_hub")' in spec and 'collect_all("hf_xet")' in spec
    assert "offline-ai-archive.exe --version" in windows and "tray --check" in windows


def test_catalog_refresh_workflow_opens_a_pull_request_and_never_pushes_main():
    text = (ROOT / ".github" / "workflows" / "catalog-refresh.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch" in text and "schedule:" in text
    assert "gh pr create" in text
    assert "git push -u origin \"$branch\"" in text
    assert "git push origin main" not in text
    assert "tools/refresh_catalog.py" in text


def test_release_installers_do_not_wait_on_the_docker_push():
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    publish = text[text.index("\n  publish:"):]
    assert "needs: [python-package, windows, macos, provenance]\n" in publish
    assert "docker" not in publish.split("steps:")[0].split("needs:")[1].splitlines()[0]
    assert "workflow_dispatch:\n    inputs:\n      tag:" in text
    assert "inputs.tag != ''" in publish
