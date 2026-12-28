"""The packaged Windows app must not run itself when it means to run pip."""

import pytest

from app.util import NO_PYTHON, pip_command, python_command


def _which(found):
    return lambda name: found.get(name)


def test_source_install_uses_its_own_python():
    assert python_command(which=_which({}), frozen=False, executable="/venv/bin/python") == ["/venv/bin/python"]


def test_packaged_app_prefers_the_windows_py_launcher():
    which = _which({"py": r"C:\Windows\py.exe", "python": r"C:\Python314\python.exe"})
    assert python_command(which=which, frozen=True, executable=r"C:\App\OfflineAIArchive.exe") == [r"C:\Windows\py.exe", "-3"]


def test_packaged_app_falls_back_to_python_on_path():
    which = _which({"python": r"C:\Python314\python.exe"})
    argv = pip_command("download", "torch", "-d", "out", which=which, frozen=True, executable=r"C:\App\OfflineAIArchive.exe")
    assert argv == [r"C:\Python314\python.exe", "-m", "pip", "download", "torch", "-d", "out"]
    assert r"C:\App\OfflineAIArchive.exe" not in argv


def test_packaged_app_without_python_explains_the_fix():
    with pytest.raises(RuntimeError) as err:
        pip_command("install", "x", which=_which({}), frozen=True, executable=r"C:\App\OfflineAIArchive.exe")
    assert str(err.value) == NO_PYTHON


def test_pip_downloads_never_run_the_packaged_app(monkeypatch):
    import sys

    from app import downloaders

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", r"C:\App\OfflineAIArchive.exe")
    monkeypatch.setattr("app.util.shutil.which", lambda name: "/opt/py/python3" if name == "python3" else None)
    spec = type("Spec", (), {"packages": ["numpy"], "dest": "wheels", "wheel_python": "3.12", "wheel_platform": "win_amd64"})()
    argv = downloaders.pip_argv(spec)
    assert argv[:4] == ["/opt/py/python3", "-m", "pip", "download"]
    assert argv[-3:] == ["numpy", "-d", "wheels"]
    assert "--platform" in argv and "--only-binary=:all:" in argv


def test_hf_install_plan_without_python_uses_the_bundled_library_or_explains(monkeypatch):
    import sys

    from app import installers
    from app.hf_download import huggingface_hub_ready

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr("app.util.shutil.which", lambda name: None)
    plan = installers.install_plan("hf", {"os": "Windows", "managers": ["winget"]})
    if huggingface_hub_ready():
        assert plan.get("library_ok") is True
        assert plan["argv"] == []
    else:
        assert plan["argv"] is None
        assert "huggingface_hub" in plan["next_action"]
        assert plan["next_action"] != NO_PYTHON
