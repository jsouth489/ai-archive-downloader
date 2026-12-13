"""Keep the Hugging Face token on this computer only, when the user asks for that.

Windows: DPAPI (CryptProtectData), so only the same Windows user can read it back.
Other systems: a file readable only by the owner (mode 0600) in the app data folder.
The token never goes into the archive state, the custom items, the catalog or the NAS.
"""

from __future__ import annotations

import os
from pathlib import Path

TOKEN_FILE = "hf_token.bin"  # noqa: S105 - a file name, not a secret
CIVITAI_TOKEN_FILE = "civitai_token.bin"  # noqa: S105 - a file name, not a secret


class PlainProtector:
    """Owner-only file. Used where DPAPI does not exist."""

    def protect(self, data: bytes) -> bytes:
        return data

    def unprotect(self, blob: bytes) -> bytes:
        return blob


class DpapiProtector:
    def _call(self, data: bytes, protect: bool) -> bytes:
        import ctypes
        from ctypes import wintypes

        class Blob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        buffer = ctypes.create_string_buffer(data, len(data))
        source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
        out = Blob()
        crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
        ok = fn(ctypes.byref(source), None, None, None, None, 0, ctypes.byref(out))
        if not ok:
            raise OSError("Windows could not protect the token for this user." if protect else "Windows could not read the saved token for this user.")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            kernel32.LocalFree(out.pbData)

    def protect(self, data: bytes) -> bytes:
        return self._call(data, True)

    def unprotect(self, blob: bytes) -> bytes:
        return self._call(blob, False)


def default_protector():
    return DpapiProtector() if os.name == "nt" else PlainProtector()


class TokenVault:
    def __init__(self, data_dir: Path | str, protector=None, filename: str = TOKEN_FILE):
        self.path = Path(data_dir) / filename
        self.protector = protector or default_protector()

    def save(self, token: str) -> None:
        blob = self.protector.protect(token.encode("utf-8"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(blob)
        os.replace(tmp, self.path)
        if os.name != "nt":
            os.chmod(self.path, 0o600)

    def load(self) -> str | None:
        try:
            blob = self.path.read_bytes()
        except OSError:
            return None
        try:
            return self.protector.unprotect(blob).decode("utf-8").strip() or None
        except (OSError, UnicodeDecodeError):
            return None

    def forget(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    def exists(self) -> bool:
        return self.path.is_file()
