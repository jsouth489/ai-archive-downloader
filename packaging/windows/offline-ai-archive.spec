# PyInstaller spec for the Windows build: one folder with two programs that share everything.
#     OfflineAIArchive.exe      the app: a double-click opens the desktop window and no console window
#     offline-ai-archive.exe    the same app as a command, for a terminal or a scheduled task
# Build from the repository root:
#     python -m pip install pyinstaller "pywebview>=5.0" "pystray>=0.19,<1" "Pillow>=10,<13"
#     python -m PyInstaller packaging/windows/offline-ai-archive.spec --noconfirm
# Without pystray and Pillow there is no tray icon, and so no Quit, so the app then keeps its
# console window and closing that window ends it.
# The result is in dist/OfflineAIArchive. The UI and the shipped catalog
# go inside the bundle as app/webui and app/shipped, where app/config.py looks for them.
# Settings, keys and state go to %APPDATA%\Offline AI Archive, never into the install folder.
import importlib.util
import pathlib

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = pathlib.Path(SPECPATH).resolve().parents[1]  # noqa: F821 - SPECPATH is set by PyInstaller

datas = [
    (str(ROOT / "static"), "app/webui"),
    (str(ROOT / "data" / "catalog.json"), "app/shipped"),
]
vendor_keys = ROOT / "app" / "vendor_keys"
if vendor_keys.is_dir():
    datas.append((str(vendor_keys), "app/vendor_keys"))

HAS_TRAY = all(importlib.util.find_spec(name) for name in ("pystray", "PIL"))
# pystray picks its backend at run time, so PyInstaller cannot see it.
TRAY_IMPORTS = ["pystray", "pystray._win32", "PIL.Image", "PIL.ImageDraw"] if HAS_TRAY else []
# pywebview on Windows hosts Edge WebView2 through WinForms and pythonnet.
WEBVIEW_DATAS, WEBVIEW_BINS, WEBVIEW_HIDDEN = collect_all("webview")
PN_DATAS, PN_BINS, PN_HIDDEN = collect_all("pythonnet")
CL_DATAS, CL_BINS, CL_HIDDEN = collect_all("clr_loader")
# huggingface_hub is imported inside the download thread, and hf_xet is a native library.
# collect_all pulls the package data and the xet binaries into the frozen folder.
HUB_DATAS, HUB_BINS, HUB_HIDDEN = collect_all("huggingface_hub")
XET_DATAS, XET_BINS, XET_HIDDEN = collect_all("hf_xet")
datas += WEBVIEW_DATAS + PN_DATAS + CL_DATAS + HUB_DATAS + XET_DATAS + collect_data_files("webview")
webview_imports = [
    "webview",
    "webview.platforms.winforms",
    "webview.platforms.edgechromium",
    "clr",
    "clr_loader",
    *WEBVIEW_HIDDEN,
    *PN_HIDDEN,
    *CL_HIDDEN,
]
hub_imports = [
    "huggingface_hub",
    "hf_xet",
    *HUB_HIDDEN,
    *XET_HIDDEN,
    *collect_submodules("huggingface_hub"),
]

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "windows" / "launcher.py")],
    pathex=[str(ROOT)],
    binaries=[*WEBVIEW_BINS, *PN_BINS, *CL_BINS, *HUB_BINS, *XET_BINS],
    datas=datas,
    hiddenimports=collect_submodules("app") + collect_submodules("uvicorn") + TRAY_IMPORTS + webview_imports + hub_imports,
    excludes=["tkinter.test", "unittest", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821


ICON = str(ROOT / "packaging" / "windows" / "app.ico")


def program(name, console):
    return EXE(pyz, a.scripts, [], exclude_binaries=True, name=name, console=console, icon=ICON)  # noqa: F821


window_app = program("OfflineAIArchive", console=not HAS_TRAY)
command = program("offline-ai-archive", console=True)
coll = COLLECT(window_app, command, a.binaries, a.datas, name="OfflineAIArchive")  # noqa: F821
