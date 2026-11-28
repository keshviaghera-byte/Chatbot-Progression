"""The daily-limit window follows the admin's time zone (docs/v2-architecture.md §10.1 step 7)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from app.admin.usage import day_window, parse_range
from app.core.errors import AppError


def test_window_in_utc() -> None:
    w = day_window("UTC", datetime(2026, 11, 28, 15, 0, tzinfo=UTC))
    assert w.start == datetime(2026, 11, 28, 0, 0, tzinfo=UTC)
    assert w.resets_at == datetime(2026, 11, 29, 0, 0, tzinfo=UTC)


def test_window_in_a_time_zone_ahead_of_utc() -> None:
    # 20:00 UTC is already 01:30 the next day in India (UTC+5:30).
    w = day_window("Asia/Kolkata", datetime(2026, 11, 28, 20, 0, tzinfo=UTC))
    assert w.start == datetime(2026, 11, 28, 18, 30, tzinfo=UTC)
    assert w.resets_at == datetime(2026, 11, 29, 18, 30, tzinfo=UTC)


def test_window_across_a_daylight_saving_change() -> None:
    # Europe/Berlin leaves summer time on 2026-10-25: that local day is 25 hours long.
    w = day_window("Europe/Berlin", datetime(2026, 10, 25, 12, 0, tzinfo=UTC))
    assert (w.resets_at - w.start).total_seconds() == 25 * 3600


def test_range_defaults_and_validation() -> None:
    start, end = parse_range(None, date(2026, 11, 28), "UTC")
    assert (start, end) == (date(2026, 10, 30), date(2026, 11, 28))
    with pytest.raises(AppError):
        parse_range(date(2026, 11, 29), date(2026, 11, 28), "UTC")
    with pytest.raises(AppError):
        parse_range(date(2025, 1, 1), date(2026, 11, 28), "UTC")
