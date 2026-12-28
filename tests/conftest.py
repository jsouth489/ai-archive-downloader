import os

os.environ["AI_ARCHIVE_NO_DEFAULT_APP"] = "1"
os.environ["AI_ARCHIVE_NO_NATIVE_PICKER"] = "1"
os.environ["AI_ARCHIVE_NO_WINDOW"] = "1"

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import DEFAULT_SETTINGS, AppConfig
from app.disk import MutableDisk
from app.main import ROOT, create_app

CATALOG = ROOT / "data" / "catalog.json"


class FakeClock:
    def __init__(self, hour: int = 12):
        self.dt = datetime(2026, 12, 12, hour, 0, 0)
        self.mono = 1_000.0

    def now(self) -> datetime:
        return self.dt

    def monotonic(self) -> float:
        return self.mono

    def advance(self, seconds: float = 0, hours: int = 0) -> None:
        self.mono += seconds
        self.dt += timedelta(seconds=seconds, hours=hours)


def prereq_runner(argv):
    name = Path(argv[0]).name.lower() if argv else ""
    if name in {"hf", "hf.exe"} and argv[1:3] == ["auth", "whoami"]:
        return (1, "", "not logged in")
    return (0, "ok", "")


TEST_TOKEN = "test-archive-token"
AUTH = {"X-Archive-Token": TEST_TOKEN}


def make_config(tmp_path: Path, **kwargs) -> AppConfig:
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    base = tmp_path / "nas"
    base.mkdir(exist_ok=True)
    settings = dict(DEFAULT_SETTINGS)
    settings.update(kwargs.pop("settings", {}))
    return AppConfig(
        base_dir=str(kwargs.pop("base_dir", base)),
        catalog_path=kwargs.pop("catalog_path", CATALOG),
        data_dir=data,
        custom_path=data / "custom_items.json",
        user_config_path=data / "user_config.json",
        fake_downloads=kwargs.pop("fake_downloads", True),
        fake_polls=kwargs.pop("fake_polls", 4),
        autostart=kwargs.pop("autostart", False),
        hf_api_base=kwargs.pop("hf_api_base", "https://huggingface.co"),
        github_api_base=kwargs.pop("github_api_base", "https://api.github.com"),
        clock=kwargs.pop("clock", None) or FakeClock(),
        disk=kwargs.pop("disk", None) or MutableDisk(10**18),
        downloader=kwargs.pop("downloader", None),
        prereq_runner=kwargs.pop("prereq_runner", prereq_runner),
        settings=settings,
        allowed_hosts=kwargs.pop("allowed_hosts", ("testserver",)),
        api_token=kwargs.pop("api_token", TEST_TOKEN),
        **kwargs,
    )


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def disk():
    return MutableDisk(10**18)


@pytest.fixture
def app(tmp_path, clock, disk):
    return create_app(make_config(tmp_path, clock=clock, disk=disk))


@pytest.fixture
def client(app):
    with TestClient(app, headers=AUTH) as test_client:
        yield test_client


def git_args(argv: list[str]) -> list[str]:
    """argv without the Windows-only "-c core.longpaths=true", so git tests read the same on every OS."""
    out = list(argv)
    for index in range(len(out) - 1):
        if out[index] == "-c" and out[index + 1] == "core.longpaths=true":
            return out[:index] + out[index + 2 :]
    return out
