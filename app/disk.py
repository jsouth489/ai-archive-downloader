"""Free-space checks. UNC paths are probed from the path itself, then parents."""

from __future__ import annotations

import shutil
from pathlib import Path


class DiskProbe:
    def free_bytes(self, path: str) -> int | None:
        raise NotImplementedError


class SystemDisk(DiskProbe):
    def free_bytes(self, path: str) -> int | None:
        candidate = path
        for _ in range(6):
            try:
                if candidate and Path(candidate).exists():
                    return int(shutil.disk_usage(candidate).free)
            except OSError:
                pass
            parent = str(Path(candidate).parent) if candidate else ""
            if not parent or parent == candidate:
                break
            candidate = parent
        try:
            return int(shutil.disk_usage(path).free)
        except OSError:
            return None


class MutableDisk(DiskProbe):
    """Test double with a settable free-byte count."""

    def __init__(self, free: int | None) -> None:
        self.free = free

    def free_bytes(self, path: str) -> int | None:
        return self.free
