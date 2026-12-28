"""Safe directory browser for choosing the archive folder."""

from __future__ import annotations

import os
import shutil
import string
import subprocess
import sys
import threading
from pathlib import Path

from app.paths import display_path, is_unc

_dialog_lock = threading.Lock()
_LOCAL_CLIENTS = frozenset({"127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1", "testclient"})
_HRESULT_CANCELLED = 0x800704C7
_COINIT_APARTMENTTHREADED = 0x2
_CLSCTX_INPROC_SERVER = 1
_FOS_PICKFOLDERS = 0x20
_FOS_FORCEFILESYSTEM = 0x40
_FOS_NOCHANGEDIR = 0x8
_FOS_PATHMUSTEXIST = 0x800
_SIGDN_FILESYSPATH = 0x80058000
_WS_POPUP = 0x80000000
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TOOLWINDOW = 0x00000080
_ASFW_ANY = -1


def normalize_folder_path(path: str) -> str:
    """Turn a typed, pasted or dialog-returned folder into the form the rest of the app stores.

    UNC paths keep the ``\\\\server\\share`` form. ``//server/share``, quoted paths and
    Windows long-path prefixes are accepted. Other paths are expanded with ``~``.
    """
    text = (path or "").strip().strip('"').strip("'")
    if not text:
        return ""
    if text.lower().startswith("file:"):
        from urllib.parse import unquote, urlparse

        parsed = urlparse(text)
        text = unquote(parsed.path or "")
        if parsed.netloc and parsed.netloc.lower() not in {"localhost", "127.0.0.1"}:
            text = "\\\\" + parsed.netloc + text.replace("/", "\\")
        elif os.name == "nt" and text.startswith("/") and len(text) >= 3 and text[2] == ":":
            text = text[1:]
    text = display_path(text)
    slashed = text.replace("/", "\\")
    if is_unc(slashed) or slashed.startswith("\\\\"):
        parts = [part for part in slashed.split("\\") if part]
        return "\\\\" + "\\".join(parts) if parts else "\\\\"
    if text.startswith("/") and not text.startswith("//"):
        # A POSIX path stays as the dialog or the user wrote it, even on Windows.
        return text
    return str(Path(text).expanduser())


def _linux_mount_roots(user: str, uid: int | None = None, exists=os.path.isdir) -> list[dict]:
    """Where Linux desktops mount USB drives and shares, so they show up without typing a path."""
    uid = (os.getuid() if hasattr(os, "getuid") else 0) if uid is None else uid
    candidates = [("mnt", "/mnt", "/mnt"), ("gvfs", "Network shares", f"/run/user/{uid}/gvfs")]
    if user:
        candidates[:0] = [("media", "Drives", f"/media/{user}"), ("run-media", "Drives", f"/run/media/{user}")]
    roots: list[dict] = []
    for ident, label, path in candidates:
        if exists(path) and not any(root["label"] == label for root in roots):
            roots.append({"id": ident, "label": label, "path": path})
    return roots


def folder_roots(nas_path: str | None = None) -> list[dict]:
    home = Path.home()
    roots = [
        {"id": "home", "label": "Home", "path": str(home)},
        {"id": "desktop", "label": "Desktop", "path": str(home / "Desktop")},
        {"id": "downloads", "label": "Downloads", "path": str(home / "Downloads")},
    ]
    if sys.platform == "darwin":
        roots.append({"id": "volumes", "label": "Volumes", "path": "/Volumes"})
    if sys.platform.startswith("linux"):
        roots.extend(_linux_mount_roots(os.environ.get("USER") or home.name))
    if sys.platform == "win32":
        for letter in string.ascii_uppercase:
            drive = f"{letter}:\\"
            if Path(drive).exists():
                roots.append({"id": f"drive-{letter}", "label": drive, "path": drive})
        roots.append({"id": "unc", "label": "Network (UNC)", "path": "\\\\"})
    if nas_path:
        roots.append({"id": "nas", "label": "NAS archive", "path": nas_path})
    return roots


def _unc_parts(path: str) -> list[str]:
    return [part for part in path.replace("/", "\\").split("\\") if part]


def _breadcrumbs(path: str) -> list[dict]:
    raw = path.replace("/", "\\") if is_unc(path) or path.startswith("\\\\") else path
    if raw.startswith("\\\\"):
        parts = _unc_parts(raw)
        crumbs = [{"name": "Network", "path": "\\\\"}]
        built = "\\\\"
        for part in parts:
            built = built.rstrip("\\") + "\\" + part
            crumbs.append({"name": part, "path": built})
        return crumbs
    current = Path(path)
    chain = []
    cursor = current
    while True:
        chain.append(cursor)
        if cursor.parent == cursor:
            break
        cursor = cursor.parent
    chain.reverse()
    return [{"name": part.name or str(part), "path": str(part)} for part in chain]


def _parent_path(path: str) -> str | None:
    if is_unc(path) or path.replace("/", "\\").startswith("\\\\"):
        parts = _unc_parts(path)
        if len(parts) <= 1:
            return "\\\\" if parts else ""
        return "\\\\" + "\\".join(parts[:-1])
    folder = Path(path)
    if folder.parent == folder:
        return None
    return str(folder.parent)


def _open_folder(path: str) -> str:
    """Return an existing folder path. UNC paths are kept as ``\\\\server\\share\\...``."""
    chosen = normalize_folder_path(path)
    if not chosen:
        raise ValueError("That path is not a folder.")
    if is_unc(chosen) or chosen == "\\\\":
        if chosen != "\\\\" and not os.path.isdir(chosen):
            raise ValueError("That path is not a folder.")
        return chosen
    folder = Path(chosen).expanduser()
    try:
        folder = folder.resolve()
    except OSError as exc:
        raise ValueError(f"Cannot open that folder: {exc}") from exc
    if not folder.exists() or not folder.is_dir():
        raise ValueError("That path is not a folder.")
    return str(folder)


def _unc_share_ready(path: str) -> None:
    if len(_unc_parts(path)) < 2:
        raise ValueError(r"Enter a full share path, such as \\server\share\folder.")
    if os.name != "nt" and not os.path.isdir(path):
        raise ValueError("That network path is not available on this computer. Mount the share, then pick the mounted folder.")


def ensure_folder(path: str) -> str:
    """Create ``path`` when it is missing, including a new folder on a reachable UNC share."""
    chosen = normalize_folder_path(path)
    if not chosen or chosen == "\\\\":
        raise ValueError("Enter a folder path.")
    if is_unc(chosen):
        _unc_share_ready(chosen)
        if os.path.isdir(chosen):
            return chosen
        try:
            os.makedirs(chosen, exist_ok=True)
        except OSError as exc:
            raise ValueError(f"Cannot create that folder: {exc}") from exc
        if not os.path.isdir(chosen):
            raise ValueError("That path is not a folder.")
        return chosen
    folder = Path(chosen).expanduser()
    if folder.exists() and not folder.is_dir():
        raise ValueError("That path is a file, not a folder.")
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(f"Cannot create that folder: {exc}") from exc
    try:
        return str(folder.resolve())
    except OSError:
        return str(folder)


def browse(path: str, query: str = "", nas_path: str | None = None, limit: int = 400) -> dict:
    roots = folder_roots(nas_path)
    chosen = (path or "").strip()
    if not chosen:
        dirs = []
        needle = (query or "").strip().lower()
        for root in roots:
            if needle and needle not in root["label"].lower() and needle not in root["path"].lower():
                continue
            dirs.append({"name": root["label"], "path": root["path"]})
        return {
            "path": "",
            "parent": None,
            "breadcrumbs": [],
            "roots": roots,
            "free_bytes": None,
            "dirs": dirs,
            "truncated": False,
        }
    chosen = normalize_folder_path(chosen) or chosen
    if chosen == "\\\\":
        return {
            "path": chosen,
            "parent": "",
            "breadcrumbs": _breadcrumbs(chosen),
            "roots": roots,
            "free_bytes": None,
            "dirs": [root for root in roots if root["id"] == "nas"],
            "truncated": False,
        }
    folder = _open_folder(chosen)
    needle = (query or "").strip().lower()
    found = []
    truncated = False
    try:
        children = sorted(Path(folder).iterdir(), key=lambda item: item.name.lower())
    except OSError as exc:
        raise ValueError(f"Cannot list that folder: {exc}") from exc
    for child in children:
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        if needle and needle not in child.name.lower():
            continue
        child_path = str(child)
        if is_unc(folder):
            child_path = folder.rstrip("\\") + "\\" + child.name
        found.append({"name": child.name, "path": child_path})
        if len(found) >= limit:
            truncated = True
            break
    free = None
    try:
        free = int(shutil.disk_usage(folder).free)
    except OSError:
        free = None
    return {
        "path": folder,
        "parent": _parent_path(folder),
        "breadcrumbs": _breadcrumbs(folder),
        "roots": roots,
        "free_bytes": free,
        "dirs": found,
        "truncated": truncated,
    }


def make_subdir(path: str, name: str) -> str:
    parent = normalize_folder_path(path)
    if not parent or parent == "\\\\":
        raise ValueError("Open a folder first, then create a new one inside it.")
    folder = ensure_folder(parent)
    cleaned = (name or "").strip().replace("\\", "").replace("/", "")
    if not cleaned or cleaned in {".", ".."} or ".." in cleaned:
        raise ValueError("Enter a folder name.")
    if any(char in cleaned for char in '<>:"|?*'):
        raise ValueError("That folder name has characters this system rejects.")
    if is_unc(folder):
        target = folder.rstrip("\\") + "\\" + cleaned
        return ensure_folder(target)
    return ensure_folder(str(Path(folder) / cleaned))


def in_container(exists=os.path.exists) -> bool:
    return bool(exists("/.dockerenv") or exists("/run/.containerenv"))


def is_local_client(host: str | None) -> bool:
    value = (host or "").strip().lower().strip("[]")
    if value.startswith("::ffff:"):
        value = value[7:]
    return value in _LOCAL_CLIENTS or value.startswith("127.")


def native_picker_blocked(client_host: str | None = None, proxied: bool = False) -> str:
    """Why the OS folder dialog should not open. Empty when it may open."""
    if os.environ.get("AI_ARCHIVE_NO_NATIVE_PICKER") == "1":
        return "The system folder dialog is turned off. Type a path or use the folder browser."
    if in_container():
        return (
            "This app is running in a container, so it cannot open a desktop folder dialog. "
            "Type or paste a path, including a UNC path such as \\\\server\\share\\folder."
        )
    if proxied:
        return "This page is opened through a proxy, so the system folder dialog cannot be shown here. Type or paste a path, or use the folder browser."
    if client_host is not None and not is_local_client(client_host):
        return (
            "The system folder dialog opens only on the computer that runs the app. "
            "Type or paste a path, including a UNC path such as \\\\server\\share\\folder."
        )
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return "No desktop session is available. Type a path or use the folder browser."
    return ""


def native_folder_dialog(initial: str = "", title: str = "", client_host: str | None = None, proxied: bool = False) -> dict:
    """Open the OS folder dialog. Headless, Docker and remote-browser sessions get a fallback flag."""
    blocked = native_picker_blocked(client_host, proxied=proxied)
    if blocked:
        return _fallback(blocked)
    prompt = (title or "").strip() or "Choose the archive folder"
    start = normalize_folder_path(initial)
    if not _dialog_lock.acquire(blocking=False):
        return _fallback("A folder dialog is already open.")
    try:
        if sys.platform == "darwin":
            return _macos_folder_dialog(prompt, start)
        if sys.platform == "win32":
            return _windows_folder_dialog(prompt, start)
        return _linux_folder_dialog(prompt, start)
    finally:
        _dialog_lock.release()


def _macos_folder_dialog(title: str, initial: str) -> dict:
    if not shutil.which("osascript"):
        return _fallback("osascript is not available. Use the folder browser.")
    safe_title = title.replace('"', '\\"')
    script = f'POSIX path of (choose folder with prompt "{safe_title}"'
    if initial and os.path.isdir(initial):
        safe_initial = initial.replace('"', '\\"')
        script += f' default location POSIX file "{safe_initial}"'
    script += ")"
    code, out, err = _run(["osascript", "-e", "activate", "-e", script], timeout=1800)
    if code != 0:
        message = (err or "").strip()
        if "User canceled" in message or "(-128)" in message or not message:
            return _cancelled("The folder dialog was closed.")
        return _fallback(message or "The macOS folder dialog was closed.")
    path = normalize_folder_path(out)
    if not path:
        return _cancelled("The folder dialog was closed.")
    return _picked(path)


def _windows_folder_dialog(title: str, initial: str) -> dict:
    try:
        status, payload = _windows_modern_dialog(title, initial)
    except Exception as exc:  # noqa: BLE001 - COM failures fall through to the older dialog
        status, payload = "error", str(exc)
    if status == "ok":
        return _picked(normalize_folder_path(payload))
    if status == "cancelled":
        return _cancelled("The folder dialog was closed.")
    return _windows_legacy_dialog(title, initial, payload)


def _windows_legacy_dialog(title: str, initial: str, modern_error: str = "") -> dict:
    script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$dialog = New-Object System.Windows.Forms.FolderBrowserDialog; "
        f"$dialog.Description = {_ps_quote(title)}; "
        "$dialog.ShowNewFolderButton = $true; "
        "if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { $dialog.SelectedPath }"
    )
    if initial:
        script = script.replace(
            "$dialog.ShowNewFolderButton = $true; ",
            f"$dialog.ShowNewFolderButton = $true; $dialog.SelectedPath = {_ps_quote(initial)}; ",
        )
    code, out, err = _run(
        ["powershell", "-NoProfile", "-STA", "-WindowStyle", "Hidden", "-Command", script],
        timeout=1800,
        hide_window=True,
    )
    path = normalize_folder_path(out)
    if path:
        return _picked(path)
    if code == 0:
        return _cancelled("The folder dialog was closed.")
    detail = (err or "").strip() or modern_error or "The Windows folder dialog could not be opened."
    return _fallback(detail + " Type a path or use the folder browser.")


def _linux_folder_dialog(title: str, initial: str) -> dict:
    start = initial if initial and os.path.isdir(initial) else str(Path.home())
    if shutil.which("zenity"):
        argv = ["zenity", "--file-selection", "--directory", "--modal", f"--title={title}", f"--filename={start}/"]
        code, out, err = _run(argv, timeout=1800)
        return _dialog_result(code, out, err, "The folder dialog was closed.")
    if shutil.which("kdialog"):
        code, out, err = _run(["kdialog", "--getexistingdirectory", start, "--title", title], timeout=1800)
        return _dialog_result(code, out, err, "The folder dialog was closed.")
    return _fallback("No folder dialog (zenity or kdialog) is installed. Use the folder browser.")


def _dialog_result(code: int, out: str, err: str, closed: str) -> dict:
    path = normalize_folder_path(out)
    if code == 0 and path:
        return _picked(path)
    if code != 0 and not (err or "").strip():
        return _cancelled(closed)
    if code != 0:
        return _cancelled((err or "").strip() or closed)
    return _cancelled(closed)


def _windows_modern_dialog(title: str, initial: str) -> tuple[str, str]:
    """Show the Vista+ Explorer folder picker (Network, Quick Access, mapped drives, UNC)."""
    box: dict[str, tuple[str, str]] = {}

    def worker() -> None:
        try:
            box["result"] = _windows_modern_dialog_sta(title, initial)
        except Exception as exc:  # noqa: BLE001
            box["result"] = ("error", str(exc))

    thread = threading.Thread(target=worker, name="windows-folder-dialog", daemon=True)
    thread.start()
    thread.join()
    return box.get("result") or ("error", "The Windows folder dialog did not return.")


def _windows_modern_dialog_sta(title: str, initial: str) -> tuple[str, str]:
    import ctypes
    from ctypes import POINTER, byref, c_long, c_void_p
    from ctypes.wintypes import DWORD, HWND, LPCWSTR, LPWSTR, UINT

    ole32 = ctypes.windll.ole32
    shell32 = ctypes.windll.shell32
    user32 = ctypes.windll.user32

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort), ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]

    def guid(text: str) -> GUID:
        value = GUID()
        ole32.CLSIDFromString(LPCWSTR(text), byref(value))
        return value

    def com_fn(ptr, index, restype, *argtypes):
        vtbl = ctypes.cast(ptr, POINTER(c_void_p))[0]
        return ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)(ctypes.cast(vtbl, POINTER(c_void_p))[index])

    def release(ptr) -> None:
        if ptr:
            com_fn(ptr, 2, ctypes.c_ulong)(ptr)

    ole32.CoInitializeEx.argtypes = [c_void_p, DWORD]
    ole32.CoInitializeEx.restype = c_long
    initialized = False
    hr_init = ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED) & 0xFFFFFFFF
    initialized = hr_init in (0, 1)  # S_OK or S_FALSE
    owner = None
    dialog = c_void_p()
    item = c_void_p()
    folder_item = c_void_p()
    try:
        clsid = guid("{DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7}")
        iid = guid("{D57C7288-D4AD-4768-BE02-9D969532D960}")
        shell_iid = guid("{43826D1E-E718-42EE-BC55-A1E261C37BFE}")
        ole32.CoCreateInstance.restype = c_long
        hr = ole32.CoCreateInstance(byref(clsid), None, _CLSCTX_INPROC_SERVER, byref(iid), byref(dialog)) & 0xFFFFFFFF
        if hr or not dialog:
            return "error", f"Could not create the Windows folder dialog (0x{hr:08X})."

        options = UINT()
        com_fn(dialog, 10, c_long, POINTER(UINT))(dialog, byref(options))
        # FOS_PICKFOLDERS keeps the Explorer New folder button, so a new folder can be made in the dialog.
        com_fn(dialog, 9, c_long, UINT)(dialog, options.value | _FOS_PICKFOLDERS | _FOS_FORCEFILESYSTEM | _FOS_NOCHANGEDIR | _FOS_PATHMUSTEXIST)
        if title:
            com_fn(dialog, 17, c_long, LPCWSTR)(dialog, title)

        start = initial if initial and os.path.isdir(initial) else ""
        if start:
            shell32.SHCreateItemFromParsingName.argtypes = [LPCWSTR, c_void_p, POINTER(GUID), POINTER(c_void_p)]
            shell32.SHCreateItemFromParsingName.restype = c_long
            if (shell32.SHCreateItemFromParsingName(start, None, byref(shell_iid), byref(folder_item)) & 0xFFFFFFFF) == 0 and folder_item:
                com_fn(dialog, 12, c_long, c_void_p)(dialog, folder_item)

        owner = _windows_dialog_owner(user32)
        show = com_fn(dialog, 3, ctypes.c_long, HWND)
        hr_show = show(dialog, owner) & 0xFFFFFFFF
        if hr_show == _HRESULT_CANCELLED:
            return "cancelled", ""
        if hr_show:
            return "error", f"The Windows folder dialog failed (0x{hr_show:08X})."

        if (com_fn(dialog, 20, c_long, POINTER(c_void_p))(dialog, byref(item)) & 0xFFFFFFFF) or not item:
            return "error", "The Windows folder dialog did not return a folder."
        path_ptr = LPWSTR()
        get_name = com_fn(item, 5, c_long, UINT, POINTER(LPWSTR))
        if (get_name(item, _SIGDN_FILESYSPATH, byref(path_ptr)) & 0xFFFFFFFF) or not path_ptr:
            return "error", "The Windows folder dialog did not return a filesystem path."
        try:
            path = path_ptr.value or ""
        finally:
            ole32.CoTaskMemFree(path_ptr)
        if not path:
            return "error", "The Windows folder dialog returned an empty path."
        return "ok", path
    finally:
        release(item)
        release(folder_item)
        release(dialog)
        if owner and owner != _existing_app_window():
            user32.DestroyWindow(owner)
        if initialized:
            ole32.CoUninitialize()


def _existing_app_window():
    try:
        from app.window import native_handle

        return native_handle()
    except Exception:  # noqa: BLE001
        return None


def _windows_dialog_owner(user32):
    """Use the desktop window when it is open, otherwise a tiny topmost owner so the picker comes forward."""
    try:
        from app.window import native_handle

        handle = native_handle()
        if handle:
            user32.SetForegroundWindow(handle)
            return handle
    except Exception:  # noqa: BLE001
        handle = None
    user32.AllowSetForegroundWindow(_ASFW_ANY)
    hwnd = user32.CreateWindowExW(
        _WS_EX_TOPMOST | _WS_EX_TOOLWINDOW,
        "STATIC",
        "Offline AI Archive",
        _WS_POPUP,
        0,
        0,
        0,
        0,
        None,
        None,
        None,
        None,
    )
    if hwnd:
        user32.ShowWindow(hwnd, 0)
        user32.SetForegroundWindow(hwnd)
    return hwnd


def _ps_quote(text: str) -> str:
    return "'" + (text or "").replace("'", "''") + "'"


def _picked(path: str) -> dict:
    return {"ok": True, "path": path, "fallback": False, "cancelled": False, "message": ""}


def _cancelled(message: str) -> dict:
    return {"ok": False, "path": "", "fallback": False, "cancelled": True, "message": message}


def _fallback(message: str) -> dict:
    return {"ok": False, "path": "", "fallback": True, "cancelled": False, "message": message}


def _run(argv: list[str], timeout: int, hide_window: bool = False) -> tuple[int, str, str]:
    kwargs: dict = {"capture_output": True, "text": True, "timeout": timeout}
    if hide_window and sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        completed = subprocess.run(argv, **kwargs)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)
    return completed.returncode, completed.stdout or "", completed.stderr or ""
