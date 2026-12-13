"""Download window checks. Hours are local time, start inclusive, end exclusive.

Days are weekday numbers, 0 for Monday through 6 for Sunday. An empty or missing list
means every day, so a state file saved before days existed behaves as it did. In a
window that runs past midnight, the early hours count as part of the day it started.
"""

from __future__ import annotations

ALL_DAYS = (0, 1, 2, 3, 4, 5, 6)
DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def clean_days(days) -> list[int]:
    picked = sorted({int(day) for day in (days or []) if str(day).lstrip("-").isdigit() and 0 <= int(day) <= 6})
    return picked or list(ALL_DAYS)


def window_is_open(hour: int, start: int, end: int, enabled: bool, override: bool, weekday: int | None = None, days=None) -> bool:
    if not enabled or override:
        return True
    start = int(start) % 24
    end = int(end) % 24
    hour = int(hour) % 24
    allowed = set(clean_days(days))
    if weekday is None or len(allowed) == 7:
        day_ok = lambda _day: True  # noqa: E731 - a one-line rule
    else:
        day_ok = lambda day: day % 7 in allowed  # noqa: E731 - a one-line rule
    if start == end:
        return day_ok(weekday or 0)
    if start < end:
        return start <= hour < end and day_ok(weekday or 0)
    if hour >= start:
        return day_ok(weekday or 0)
    if hour < end:
        return day_ok((weekday or 0) - 1)  # the window opened the evening before
    return False


def days_text(days) -> str:
    picked = clean_days(days)
    if len(picked) == 7:
        return ""
    return ", " + " ".join(DAY_NAMES[day] for day in picked)


def window_message(hour: int, start: int, end: int, enabled: bool, override: bool, weekday: int | None = None, days=None) -> str:
    if not enabled:
        return "Schedule is off. Downloads can start any time."
    if override:
        return "Manual override is on. Downloads can start outside the window."
    span = f"{start:02d}:00-{end:02d}:00{days_text(days)}"
    if window_is_open(hour, start, end, enabled, override, weekday, days):
        return f"Inside the download window ({span})."
    return f"Outside the download window ({span}). New pulls wait unless you override."
