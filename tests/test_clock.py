from datetime import timedelta

import pytest

from peopleos.kernel.clock import Clock, parse_duration


def test_parse_duration():
    assert parse_duration("P3D") == timedelta(days=3)
    assert parse_duration("PT24H") == timedelta(hours=24)
    assert parse_duration("PT12H30M") == timedelta(hours=12, minutes=30)
    with pytest.raises(ValueError):
        parse_duration("3 days")


def test_scaled_timer():
    c = Clock(scale=8640)  # one day in ten seconds
    due = c.after("P1D")
    assert timedelta(seconds=9) < (due - c.now()) < timedelta(seconds=11)
    with pytest.raises(ValueError):
        Clock(scale=0)
