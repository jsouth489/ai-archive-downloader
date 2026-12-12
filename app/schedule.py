"""Download window checks. Hours are local time, start inclusive, end exclusive."""

from __future__ import annotations


def window_is_open(hour: int, start: int, end: int, enabled: bool, override: bool) -> bool:
    if not enabled or override:
        return True
    start = int(start) % 24
    end = int(end) % 24
    hour = int(hour) % 24
    if start == end:
        return True
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def window_message(hour: int, start: int, end: int, enabled: bool, override: bool) -> str:
    if not enabled:
        return "Schedule is off. Downloads can start any time."
    if override:
        return "Manual override is on. Downloads can start outside the window."
    if window_is_open(hour, start, end, enabled, override):
        return f"Inside the download window ({start:02d}:00-{end:02d}:00)."
    return f"Outside the download window ({start:02d}:00-{end:02d}:00). New pulls wait unless you override."
