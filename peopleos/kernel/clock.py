"""Time for the kernel.

Why a clock object? Demo timers (reminders, SLAs, the T-minus exit plan) must be visible in
minutes, not days. `DEMO_TIME_SCALE=8640` makes one day pass in ten seconds for *durations*
such as "remind after 24h". Calendar rules (notice periods, settlement deadlines) always use
real dates: scaling never changes a legal computation.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

_ISO_DURATION = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)


def parse_duration(text: str) -> timedelta:
    """Parse a subset of ISO-8601 durations: P3D, PT24H, PT12H30M, PT10S."""
    m = _ISO_DURATION.match(text.strip().upper())
    if not m or text.strip().upper() == "P":
        raise ValueError(f"unsupported ISO-8601 duration: {text!r}")
    parts = {k: int(v) for k, v in m.groupdict().items() if v}
    return timedelta(
        days=parts.get("days", 0),
        hours=parts.get("hours", 0),
        minutes=parts.get("minutes", 0),
        seconds=parts.get("seconds", 0),
    )


class Clock:
    def __init__(self, scale: float = 1.0) -> None:
        if scale <= 0:
            raise ValueError("time scale must be positive")
        self.scale = scale
        self.offset = timedelta(0)

    def now(self) -> datetime:
        return datetime.now(UTC) + self.offset

    def advance(self, duration: timedelta | str) -> datetime:
        """Move this clock forward (tests and the demo's fast-forward button). Never backwards."""
        if isinstance(duration, str):
            duration = parse_duration(duration)
        if duration < timedelta(0):
            raise ValueError("a clock only moves forward")
        self.offset += duration
        return self.now()

    def scaled(self, duration: timedelta | str) -> timedelta:
        """A duration as it elapses on this clock (durations shrink at demo speed; dates never do)."""
        if isinstance(duration, str):
            duration = parse_duration(duration)
        return duration / self.scale

    def after(self, duration: timedelta | str) -> datetime:
        """Absolute time at which a *scaled* duration elapses (demo-friendly timers)."""
        if isinstance(duration, str):
            duration = parse_duration(duration)
        return self.now() + duration / self.scale


def default_clock() -> Clock:
    from peopleos.settings import get_settings

    return Clock(scale=get_settings().demo_time_scale)
