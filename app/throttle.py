"""Token-bucket bandwidth cap shared by the queue."""

from __future__ import annotations


class RateLimiter:
    def __init__(self, clock) -> None:
        self.clock = clock
        self.enabled = False
        self.bytes_per_sec = 0.0
        self.tokens = 0.0
        self.burst = 0.0
        self._last = None

    def configure(self, enabled: bool, megabytes_per_sec: float) -> None:
        self.enabled = bool(enabled) and megabytes_per_sec > 0
        self.bytes_per_sec = max(0.0, float(megabytes_per_sec)) * 1_000_000
        self.burst = self.bytes_per_sec
        self.tokens = self.burst
        self._last = self.clock.monotonic()

    def allow(self, nbytes: int) -> int:
        """Return how many of ``nbytes`` may be transferred now."""
        if nbytes <= 0:
            return 0
        if not self.enabled or self.bytes_per_sec <= 0:
            return int(nbytes)
        now = self.clock.monotonic()
        last = self._last if self._last is not None else now
        elapsed = max(0.0, now - last)
        self._last = now
        self.tokens = min(self.burst, self.tokens + elapsed * self.bytes_per_sec)
        take = min(int(nbytes), int(self.tokens))
        self.tokens -= take
        return take
