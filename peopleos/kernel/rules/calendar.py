"""Working-day calendar built from the company's holidays and working week.

Calendar rules are never scaled by the demo clock: a statutory deadline of two working days is two
working days whether the demo runs at 1x or 1000x.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date, timedelta
from typing import Any

WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


class WorkingCalendar:
    def __init__(
        self,
        holidays: Iterable[date],
        working_week: Iterable[str] = ("mon", "tue", "wed", "thu", "fri"),
    ) -> None:
        self.holidays = set(holidays)
        self.working_days = {WEEKDAYS[d.lower()[:3]] for d in working_week}

    def is_working_day(self, d: date) -> bool:
        return d.weekday() in self.working_days and d not in self.holidays

    def next_working_day(self, d: date, inclusive: bool = True) -> date:
        cur = d if inclusive else d + timedelta(days=1)
        while not self.is_working_day(cur):
            cur += timedelta(days=1)
        return cur

    def previous_working_day(self, d: date, inclusive: bool = True) -> date:
        cur = d if inclusive else d - timedelta(days=1)
        while not self.is_working_day(cur):
            cur -= timedelta(days=1)
        return cur

    def add_working_days(self, d: date, n: int) -> date:
        """n working days after d (n may be negative). d itself does not count."""
        step = 1 if n >= 0 else -1
        remaining = abs(n)
        cur = d
        while remaining > 0:
            cur += timedelta(days=step)
            if self.is_working_day(cur):
                remaining -= 1
        return cur

    def working_days_between(self, a: date, b: date) -> int:
        """Working days in (a, b]: the count of working days after a up to and including b."""
        if b < a:
            return -self.working_days_between(b, a)
        count = 0
        cur = a
        while cur < b:
            cur += timedelta(days=1)
            if self.is_working_day(cur):
                count += 1
        return count

    def functions(self) -> dict[str, Callable[..., Any]]:
        """Whitelisted functions for rule expressions."""
        return {
            "is_working_day": lambda d: self.is_working_day(_d(d)),
            "next_working_day": lambda d: self.next_working_day(_d(d)),
            "add_working_days": lambda d, n: self.add_working_days(_d(d), int(n)),
            "working_days_between": lambda a, b: self.working_days_between(_d(a), _d(b)),
        }


def _d(value: object) -> date:
    from peopleos.kernel.rules.expr import _to_date

    return _to_date(value)
