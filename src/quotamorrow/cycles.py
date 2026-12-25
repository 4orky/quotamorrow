"""Pure functions for reset cycles, renewals and expiry countdowns.

Every function takes an explicit, timezone-aware `now` so results are
deterministic and easy to test. Calendar cycles (daily, weekly, monthly) are
evaluated in the item's IANA time zone, so the wall-clock reset time stays
fixed across daylight-saving transitions.

Daylight-saving rules for calendar cycles:

* A reset time that does not exist (spring-forward gap) is moved forward by the
  length of the gap, e.g. 02:30 becomes 03:30 when clocks jump 02:00 -> 03:00.
* A reset time that occurs twice (fall-back overlap) uses the first occurrence.
  A daily reset therefore happens once per local day; the repeated wall-clock
  time does not trigger a second reset.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from quotamorrow.models import WEEKDAY_NAMES, Item, format_duration, to_utc

UTC = timezone.utc


@dataclass(frozen=True)
class Event:
    """The next thing that happens to an item."""

    kind: str  # renewal | end | expiry | reset
    at: datetime  # aware, in the item's time zone

    @property
    def overdue(self) -> bool:
        return False


def resolve_local(naive: datetime, tz: ZoneInfo) -> datetime:
    """Attach *tz* to a naive wall-clock time, handling DST gaps and overlaps."""
    if naive.tzinfo is not None:
        raise ValueError("resolve_local expects a naive datetime")
    first = naive.replace(tzinfo=tz, fold=0)
    back = first.astimezone(UTC).astimezone(tz)
    if back.replace(tzinfo=None) == naive:
        # Exists. fold=0 is the earlier instant when the time is ambiguous.
        return first
    # Gap: fold=0 is interpreted with the pre-transition offset, which maps the
    # wall time forward by the gap length. Normalise so the result is valid.
    return back


def _local_now(now: datetime, tz: ZoneInfo) -> datetime:
    return to_utc(now).astimezone(tz)


def _add_months(year: int, month: int, count: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + count
    return index // 12, index % 12 + 1


def clamp_day(year: int, month: int, day: int) -> int:
    """Clamp *day* to the last day of the month (31 -> Feb 28/29, Apr 30)."""
    return min(day, calendar.monthrange(year, month)[1])


def next_daily(now: datetime, tz: ZoneInfo, at: time) -> datetime:
    local = _local_now(now, tz)
    for offset in range(0, 3):
        d = local.date() + timedelta(days=offset)
        candidate = resolve_local(datetime.combine(d, at), tz)
        if to_utc(candidate) >= to_utc(now):
            return candidate
    raise RuntimeError("no daily occurrence found")  # pragma: no cover


def next_weekly(now: datetime, tz: ZoneInfo, weekday: int, at: time) -> datetime:
    local = _local_now(now, tz)
    days_ahead = (weekday - local.weekday()) % 7
    for extra in (0, 7, 14):
        d = local.date() + timedelta(days=days_ahead + extra)
        candidate = resolve_local(datetime.combine(d, at), tz)
        if to_utc(candidate) >= to_utc(now):
            return candidate
    raise RuntimeError("no weekly occurrence found")  # pragma: no cover


def monthly_occurrence(year: int, month: int, day: int, at: time, tz: ZoneInfo) -> datetime:
    d = date(year, month, clamp_day(year, month, day))
    return resolve_local(datetime.combine(d, at), tz)


def next_monthly(now: datetime, tz: ZoneInfo, day: int, at: time) -> datetime:
    local = _local_now(now, tz)
    for offset in range(0, 3):
        year, month = _add_months(local.year, local.month, offset)
        candidate = monthly_occurrence(year, month, day, at, tz)
        if to_utc(candidate) >= to_utc(now):
            return candidate
    raise RuntimeError("no monthly occurrence found")  # pragma: no cover


def next_interval(now: datetime, anchor: datetime, every: timedelta) -> datetime:
    """Next instant anchor + k * every that is >= now (the anchor if it is in the future)."""
    now_utc = to_utc(now)
    anchor_utc = to_utc(anchor)
    if anchor_utc >= now_utc:
        return anchor_utc
    steps = (now_utc - anchor_utc) // every
    candidate = anchor_utc + steps * every
    if candidate < now_utc:
        candidate += every
    return candidate


def previous_interval(now: datetime, anchor: datetime, every: timedelta) -> datetime | None:
    """Most recent interval boundary <= now, or None if the anchor is in the future."""
    nxt = next_interval(now, anchor, every)
    if nxt == to_utc(now):
        return nxt
    prev = nxt - every
    if prev < to_utc(anchor):
        return None
    return prev


def next_cycle(item: Item, now: datetime) -> datetime | None:
    """Next reset/renewal instant of the item's cycle, or None.

    Returns None when the item has no cycle, or when the cycle is a rolling
    window (a rolling window has no fixed reset instant).
    """
    kind = item.cycle_kind
    if kind is None or kind == "rolling":
        return None
    tz = ZoneInfo(item.timezone)
    at = item.cycle_at or time(0, 0)
    if kind == "daily":
        return next_daily(now, tz, at)
    if kind == "weekly":
        assert item.cycle_weekday is not None
        return next_weekly(now, tz, item.cycle_weekday, at)
    if kind == "monthly":
        assert item.cycle_day is not None
        return next_monthly(now, tz, item.cycle_day, at)
    if kind == "interval":
        assert item.cycle_anchor is not None and item.cycle_every is not None
        return next_interval(now, item.cycle_anchor, item.cycle_every).astimezone(tz)
    raise ValueError(f"unknown cycle kind {kind!r}")


def previous_cycle(item: Item, now: datetime) -> datetime | None:
    """Most recent reset/renewal instant at or before *now*, or None."""
    kind = item.cycle_kind
    if kind is None or kind == "rolling":
        return None
    tz = ZoneInfo(item.timezone)
    at = item.cycle_at or time(0, 0)
    local = _local_now(now, tz)
    now_utc = to_utc(now)
    if kind == "daily":
        for offset in range(0, 3):
            c = resolve_local(datetime.combine(local.date() - timedelta(days=offset), at), tz)
            if to_utc(c) <= now_utc:
                return c
    elif kind == "weekly":
        assert item.cycle_weekday is not None
        back = (local.weekday() - item.cycle_weekday) % 7
        for extra in (0, 7, 14):
            c = resolve_local(datetime.combine(local.date() - timedelta(days=back + extra), at), tz)
            if to_utc(c) <= now_utc:
                return c
    elif kind == "monthly":
        assert item.cycle_day is not None
        for offset in range(0, 3):
            year, month = _add_months(local.year, local.month, -offset)
            c = monthly_occurrence(year, month, item.cycle_day, at, tz)
            if to_utc(c) <= now_utc:
                return c
    elif kind == "interval":
        assert item.cycle_anchor is not None and item.cycle_every is not None
        prev = previous_interval(now, item.cycle_anchor, item.cycle_every)
        return None if prev is None else prev.astimezone(tz)
    else:
        raise ValueError(f"unknown cycle kind {kind!r}")
    return None  # pragma: no cover


def next_event(item: Item, now: datetime) -> tuple[str, datetime] | None:
    """Return (event kind, aware datetime) for the item's next relevant moment.

    * subscription: next renewal (auto-renew) or end date. With a cycle, the
      next cycle occurrence; a subscription whose first due date is still in
      the future reports that date. Without auto-renew the event is "end" and
      a past date is reported as-is (overdue / ended).
    * credit / api_key: the expiry instant ("expiry"), past dates included.
    * free_quota: the next reset ("reset"); None for rolling windows.
    """
    tz = ZoneInfo(item.timezone)
    if item.type in ("credit", "api_key"):
        if item.expires_at is None:
            return None
        return "expiry", item.expires_at.astimezone(tz)

    if item.type == "free_quota":
        nxt = next_cycle(item, now)
        return None if nxt is None else ("reset", nxt)

    if item.type == "subscription":
        renews = bool(item.auto_renew)
        kind = "renewal" if renews else "end"
        due = item.next_due.astimezone(tz) if item.next_due is not None else None
        if due is not None and to_utc(due) >= to_utc(now):
            return kind, due
        if item.cycle_kind is not None and item.cycle_kind != "rolling":
            if renews or due is None:
                nxt = next_cycle(item, now)
                if nxt is not None:
                    return kind, nxt
        if due is not None:
            # Past due: non-renewing, or renewing without a cycle to project from.
            return kind, due
        if item.cycle_kind == "rolling":
            return None
        return None

    raise ValueError(f"unknown item type {item.type!r}")


def describe_cycle(item: Item) -> str:
    """Short human description of a cycle, e.g. 'monthly on day 31 at 00:00'."""
    kind = item.cycle_kind
    if kind is None:
        return "-"
    at = (item.cycle_at or time(0, 0)).strftime("%H:%M")
    tz = item.timezone
    if kind == "daily":
        return f"daily at {at} {tz}"
    if kind == "weekly":
        wd = WEEKDAY_NAMES[item.cycle_weekday] if item.cycle_weekday is not None else "?"
        return f"weekly on {wd} at {at} {tz}"
    if kind == "monthly":
        return f"monthly on day {item.cycle_day} at {at} {tz}"
    if kind == "interval":
        every = format_duration(item.cycle_every) if item.cycle_every else "?"
        return f"every {every}"
    if kind == "rolling":
        window = format_duration(item.cycle_window) if item.cycle_window else "?"
        return f"rolling {window} window"
    return kind
