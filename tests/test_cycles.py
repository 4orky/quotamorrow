"""Tests for the reset cycle and time zone engine."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from quotamorrow.cycles import (
    clamp_day,
    next_cycle,
    next_daily,
    next_interval,
    next_monthly,
    next_weekly,
    previous_cycle,
    resolve_local,
)
from quotamorrow.models import Item

UTC = timezone.utc
NY = ZoneInfo("America/New_York")
SH = ZoneInfo("Asia/Shanghai")
BERLIN = ZoneInfo("Europe/Berlin")


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def quota(kind: str, tz: str = "UTC", **kw) -> Item:
    return Item(type="free_quota", provider="p", name="n", timezone=tz, cycle_kind=kind, **kw)


# -- daily -----------------------------------------------------------------


def test_daily_later_today():
    now = datetime(2026, 12, 26, 3, 0, tzinfo=SH)
    nxt = next_daily(now, SH, datetime(2026, 1, 1, 8, 30).time())
    assert nxt == datetime(2026, 12, 26, 8, 30, tzinfo=SH)


def test_daily_rolls_to_tomorrow_when_passed():
    now = datetime(2026, 12, 26, 9, 0, tzinfo=SH)
    nxt = next_daily(now, SH, datetime(2026, 1, 1, 8, 30).time())
    assert nxt == datetime(2026, 12, 27, 8, 30, tzinfo=SH)


def test_daily_exactly_at_reset_is_due_now():
    now = datetime(2026, 12, 26, 8, 30, tzinfo=SH)
    nxt = next_daily(now, SH, datetime(2026, 1, 1, 8, 30).time())
    assert nxt == now


def test_daily_uses_item_timezone_not_utc():
    # 2026-12-26 03:00 Shanghai == 2026-12-25 19:00 UTC == 2026-12-25 11:00 PST
    now = datetime(2026, 12, 26, 3, 0, tzinfo=SH)
    la = ZoneInfo("America/Los_Angeles")
    nxt = next_daily(now, la, datetime(2026, 1, 1, 0, 0).time())
    assert nxt.astimezone(la) == datetime(2026, 12, 26, 0, 0, tzinfo=la)
    assert nxt.astimezone(UTC) == utc(2026, 12, 26, 8, 0)


# -- weekly ----------------------------------------------------------------


def test_weekly_same_day_before_time():
    # 2026-12-26 is a Saturday
    now = datetime(2026, 12, 26, 3, 0, tzinfo=UTC)
    nxt = next_weekly(now, ZoneInfo("UTC"), 5, datetime(2026, 1, 1, 9, 0).time())
    assert nxt == utc(2026, 12, 26, 9, 0)


def test_weekly_same_day_after_time_goes_next_week():
    now = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    nxt = next_weekly(now, ZoneInfo("UTC"), 5, datetime(2026, 1, 1, 9, 0).time())
    assert nxt == utc(2027, 1, 2, 9, 0)


def test_weekly_monday():
    now = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    nxt = next_weekly(now, ZoneInfo("UTC"), 0, datetime(2026, 1, 1, 0, 0).time())
    assert nxt == utc(2026, 12, 28, 0, 0)
    assert nxt.weekday() == 0


# -- monthly ---------------------------------------------------------------


def test_clamp_day():
    assert clamp_day(2026, 2, 31) == 28
    assert clamp_day(2028, 2, 31) == 29
    assert clamp_day(2026, 4, 31) == 30
    assert clamp_day(2026, 1, 31) == 31
    assert clamp_day(2100, 2, 29) == 28  # 2100 is not a leap year


def test_monthly_day_31_clamps_to_february():
    now = utc(2026, 2, 1, 0, 0)
    nxt = next_monthly(now, ZoneInfo("UTC"), 31, datetime(2026, 1, 1, 0, 0).time())
    assert nxt == utc(2026, 2, 28, 0, 0)


def test_monthly_day_31_leap_year_february():
    now = utc(2028, 2, 1, 0, 0)
    nxt = next_monthly(now, ZoneInfo("UTC"), 31, datetime(2026, 1, 1, 12, 0).time())
    assert nxt == utc(2028, 2, 29, 12, 0)


def test_monthly_day_31_clamps_to_april_30():
    now = utc(2026, 4, 1, 0, 0)
    nxt = next_monthly(now, ZoneInfo("UTC"), 31, datetime(2026, 1, 1, 0, 0).time())
    assert nxt == utc(2026, 4, 30, 0, 0)


def test_monthly_after_clamped_day_goes_to_next_month():
    # Feb 28 2026 00:00 has passed at Feb 28 00:01, next is Mar 31
    now = utc(2026, 2, 28, 0, 1)
    nxt = next_monthly(now, ZoneInfo("UTC"), 31, datetime(2026, 1, 1, 0, 0).time())
    assert nxt == utc(2026, 3, 31, 0, 0)


def test_monthly_december_rolls_into_january():
    now = utc(2026, 12, 31, 0, 1)
    nxt = next_monthly(now, ZoneInfo("UTC"), 31, datetime(2026, 1, 1, 0, 0).time())
    assert nxt == utc(2027, 1, 31, 0, 0)


def test_monthly_in_timezone():
    now = datetime(2026, 12, 26, 3, 0, tzinfo=SH)
    nxt = next_monthly(now, SH, 31, datetime(2026, 1, 1, 0, 0).time())
    assert nxt == datetime(2026, 12, 31, 0, 0, tzinfo=SH)


# -- interval --------------------------------------------------------------


def test_interval_future_anchor_is_next():
    anchor = utc(2026, 12, 27, 0, 0)
    assert next_interval(utc(2026, 12, 26, 0, 0), anchor, timedelta(hours=12)) == anchor


def test_interval_every_12_hours():
    anchor = utc(2026, 12, 1, 0, 0)
    nxt = next_interval(utc(2026, 12, 26, 5, 0), anchor, timedelta(hours=12))
    assert nxt == utc(2026, 12, 26, 12, 0)


def test_interval_on_boundary_returns_boundary():
    anchor = utc(2026, 12, 1, 0, 0)
    nxt = next_interval(utc(2026, 12, 26, 12, 0), anchor, timedelta(hours=12))
    assert nxt == utc(2026, 12, 26, 12, 0)


def test_interval_every_3_days():
    anchor = utc(2026, 12, 1, 6, 0)
    nxt = next_interval(utc(2026, 12, 26, 0, 0), anchor, timedelta(days=3))
    assert nxt == utc(2026, 12, 28, 6, 0)


def test_interval_is_elapsed_time_across_dst():
    # Anchor 2026-03-07 12:00 New York (EST). Every 1 day of elapsed time.
    anchor = datetime(2026, 3, 7, 12, 0, tzinfo=NY)
    now = datetime(2026, 3, 8, 12, 0, tzinfo=NY)  # after spring forward
    # 23 elapsed hours after the anchor: the next boundary is anchor + 24h.
    nxt = next_interval(now, anchor, timedelta(days=1))
    assert nxt.astimezone(UTC) == anchor.astimezone(UTC) + timedelta(days=1)
    # The wall clock moved by one hour because 24 elapsed hours crossed DST.
    assert nxt.astimezone(NY).replace(tzinfo=None) == datetime(2026, 3, 8, 13, 0)


# -- rolling ---------------------------------------------------------------


def test_rolling_has_no_fixed_reset():
    item = quota("rolling", cycle_window=timedelta(hours=5))
    assert next_cycle(item, utc(2026, 12, 26)) is None
    assert previous_cycle(item, utc(2026, 12, 26)) is None


# -- DST -------------------------------------------------------------------


def test_spring_forward_gap_moves_reset_forward():
    # US DST starts 2026-03-08: 02:00 -> 03:00. 02:30 does not exist.
    resolved = resolve_local(datetime(2026, 3, 8, 2, 30), NY)
    assert resolved.astimezone(UTC) == utc(2026, 3, 8, 7, 30)
    assert resolved.hour == 3 and resolved.minute == 30


def test_daily_across_spring_forward_gap():
    now = datetime(2026, 3, 8, 0, 0, tzinfo=NY)
    item = quota("daily", "America/New_York", cycle_at=datetime(2026, 1, 1, 2, 30).time())
    nxt = next_cycle(item, now)
    assert nxt is not None
    assert nxt.astimezone(UTC) == utc(2026, 3, 8, 7, 30)
    # The following day is back to the normal wall-clock time.
    after = next_cycle(item, nxt + timedelta(minutes=1))
    assert after is not None
    assert after.astimezone(NY).replace(tzinfo=None) == datetime(2026, 3, 9, 2, 30)


def test_fall_back_overlap_uses_first_occurrence():
    # US DST ends 2026-11-01: 02:00 -> 01:00. 01:30 happens twice.
    resolved = resolve_local(datetime(2026, 11, 1, 1, 30), NY)
    assert resolved.astimezone(UTC) == utc(2026, 11, 1, 5, 30)  # EDT, the first 01:30
    assert resolved.utcoffset() == timedelta(hours=-4)


def test_daily_during_fall_back_does_not_reset_twice():
    # A daily reset happens once per local day: after the first 01:30 the next
    # one is the following day, not the repeated 01:30.
    first = datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
    now = first + timedelta(minutes=15)
    nxt = next_daily(now, NY, datetime(2026, 1, 1, 1, 30).time())
    assert nxt.astimezone(UTC) == utc(2026, 11, 2, 6, 30)


def test_europe_berlin_dst():
    # EU DST starts 2026-03-29: 02:00 -> 03:00 CET->CEST.
    now = datetime(2026, 3, 29, 0, 0, tzinfo=BERLIN)
    nxt = next_daily(now, BERLIN, datetime(2026, 1, 1, 2, 30).time())
    assert nxt.astimezone(UTC) == utc(2026, 3, 29, 1, 30)
    assert nxt.astimezone(BERLIN).hour == 3


def test_southern_hemisphere_dst_sydney():
    sydney = ZoneInfo("Australia/Sydney")
    # DST ends 2026-04-05: 03:00 -> 02:00. 02:30 occurs twice; first is AEDT (+11).
    resolved = resolve_local(datetime(2026, 4, 5, 2, 30), sydney)
    assert resolved.utcoffset() == timedelta(hours=11)


# -- previous --------------------------------------------------------------


def test_previous_daily_and_monthly():
    now = utc(2026, 3, 15, 10, 0)
    daily = quota("daily", cycle_at=datetime(2026, 1, 1, 12, 0).time())
    assert previous_cycle(daily, now) == utc(2026, 3, 14, 12, 0)
    monthly = quota("monthly", cycle_day=31, cycle_at=datetime(2026, 1, 1, 0, 0).time())
    assert previous_cycle(monthly, utc(2026, 3, 1, 0, 0)) == utc(2026, 2, 28, 0, 0)


def test_previous_interval_before_anchor_is_none():
    item = quota("interval", cycle_every=timedelta(hours=6), cycle_anchor=utc(2026, 12, 30))
    assert previous_cycle(item, utc(2026, 12, 26)) is None


@pytest.mark.parametrize("kind", ["daily", "weekly", "monthly", "interval"])
def test_next_is_never_before_now(kind):
    kw = {
        "daily": {"cycle_at": datetime(2026, 1, 1, 4, 0).time()},
        "weekly": {"cycle_weekday": 2, "cycle_at": datetime(2026, 1, 1, 4, 0).time()},
        "monthly": {"cycle_day": 31, "cycle_at": datetime(2026, 1, 1, 4, 0).time()},
        "interval": {"cycle_every": timedelta(hours=7), "cycle_anchor": utc(2026, 1, 1)},
    }[kind]
    item = quota(kind, "America/New_York", **kw)
    start = utc(2026, 1, 1)
    for hours in range(0, 24 * 400, 37):
        now = start + timedelta(hours=hours)
        nxt = next_cycle(item, now)
        assert nxt is not None
        assert nxt.astimezone(UTC) >= now
