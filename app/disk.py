"""Free-space checks. UNC paths are probed from the path itself, then parents."""

from __future__ import annotations

import shutil
import time
from pathlib import Path


class DiskProbe:
    def free_bytes(self, path: str) -> int | None:
        raise NotImplementedError


class SystemDisk(DiskProbe):
    """Measures free space, and remembers it for a few seconds because NAS calls are slow."""

    CACHE_SECONDS = 5.0

    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, int | None]] = {}

    def free_bytes(self, path: str) -> int | None:
        now = time.monotonic()
        cached = self._cache.get(path)
        if cached and now - cached[0] < self.CACHE_SECONDS:
            return cached[1]
        value = self._measure(path)
        self._cache[path] = (now, value)
        return value

    def _measure(self, path: str) -> int | None:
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
