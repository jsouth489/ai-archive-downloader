# PyInstaller spec for the Windows build (one folder, console window kept for the log).
# Build from the repository root:
#     python -m pip install pyinstaller
#     python -m PyInstaller packaging/windows/offline-ai-archive.spec --noconfirm
# The result is dist/OfflineAIArchive/OfflineAIArchive.exe. The UI and the shipped catalog
# go inside the bundle as app/webui and app/shipped, where app/config.py looks for them.
# Settings, keys and state go to %APPDATA%\Offline AI Archive, never into the install folder.
import pathlib

from PyInstaller.utils.hooks import collect_submodules

ROOT = pathlib.Path(SPECPATH).resolve().parents[1]  # noqa: F821 - SPECPATH is set by PyInstaller

datas = [
    (str(ROOT / "static"), "app/webui"),
    (str(ROOT / "data" / "catalog.json"), "app/shipped"),
]
vendor_keys = ROOT / "app" / "vendor_keys"
if vendor_keys.is_dir():
    datas.append((str(vendor_keys), "app/vendor_keys"))

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "windows" / "launcher.py")],
    pathex=[str(ROOT)],
    datas=datas,
    hiddenimports=collect_submodules("app") + collect_submodules("uvicorn"),
    excludes=["tkinter.test", "unittest", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="OfflineAIArchive",
    console=True,
    icon=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="OfflineAIArchive")  # noqa: F821
