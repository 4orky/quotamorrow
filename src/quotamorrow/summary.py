"""Usage, remaining quota and budget calculations for status, check and export.

All functions are pure with respect to an explicit, timezone-aware `now`.

Rules
-----
* free_quota with a calendar/interval cycle: usage since the most recent reset
  (records at or after the last reset and at or before `now`).
* free_quota with a rolling window: usage with `now - window < occurred_at <= now`.
  The next roll-off is the earliest such record plus the window length, i.e. the
  moment the oldest usage inside the window stops counting.
* credit: all usage recorded at or before `now` (credits do not reset).
* subscription / api_key: usage in the current calendar month of the item's zone.
* Budgets are monthly, in calendar months: the overall budget uses the system
  time zone, a per-item budget uses the item's time zone. Spending is the sum of
  `cost` of usage records in that currency.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from quotamorrow.cycles import previous_cycle
from quotamorrow.models import Budget, Item, UsageRecord, decimal_text, to_utc
from quotamorrow.cycles import resolve_local

ZERO = Decimal("0")


def _pct(part: Decimal, whole: Decimal | None) -> Decimal | None:
    if whole is None:
        return None
    if whole == 0:
        return Decimal("100") if part > 0 else Decimal("0")
    return (part / whole * 100).quantize(Decimal("0.1"))


def month_bounds(now: datetime, tz_name: str) -> tuple[datetime, datetime]:
    tz = ZoneInfo(tz_name)
    local = to_utc(now).astimezone(tz)
    start = resolve_local(datetime(local.year, local.month, 1), tz)
    if local.month == 12:
        nxt = datetime(local.year + 1, 1, 1)
    else:
        nxt = datetime(local.year, local.month + 1, 1)
    return start, resolve_local(nxt, tz)


@dataclass
class UsageSummary:
    used: Decimal
    unit: str | None
    records: int
    period: str  # cycle | rolling | lifetime | month
    period_start: datetime | None
    limit: Decimal | None = None
    remaining: Decimal | None = None
    percent: Decimal | None = None
    rolls_off_at: datetime | None = None
    cost_by_currency: dict[str, Decimal] | None = None
    unit_mismatch: int = 0


def summarize_usage(item: Item, records: list[UsageRecord], now: datetime) -> UsageSummary:
    now_utc = to_utc(now)
    mine = [r for r in records if r.item_id == item.id and to_utc(r.occurred_at) <= now_utc]
    rolls_off = None
    limit = None
    if item.type == "free_quota" and item.cycle_kind == "rolling":
        window = item.cycle_window or timedelta(0)
        start = now_utc - window
        inside = [r for r in mine if to_utc(r.occurred_at) > start]
        period = "rolling"
        period_start: datetime | None = start
        limit = item.limit_amount
        if inside:
            earliest = min(to_utc(r.occurred_at) for r in inside)
            rolls_off = earliest + window
    elif item.type == "free_quota":
        prev = previous_cycle(item, now)
        start_prev = to_utc(prev) if prev is not None else None
        inside = [r for r in mine if start_prev is None or to_utc(r.occurred_at) >= start_prev]
        period = "cycle"
        period_start = start_prev
        limit = item.limit_amount
    elif item.type == "credit":
        inside = mine
        period = "lifetime"
        period_start = None
        limit = item.amount
    else:
        start_month, _ = month_bounds(now, item.timezone)
        inside = [r for r in mine if to_utc(r.occurred_at) >= to_utc(start_month)]
        period = "month"
        period_start = start_month

    used = ZERO
    mismatch = 0
    costs: dict[str, Decimal] = {}
    for r in inside:
        if r.cost is not None and r.currency:
            costs[r.currency] = costs.get(r.currency, ZERO) + r.cost
        if item.type in ("free_quota", "credit"):
            if r.unit and item.unit and r.unit.strip().lower() != item.unit.strip().lower():
                mismatch += 1
                continue
        used += r.amount
    remaining = None if limit is None else limit - used
    return UsageSummary(
        used=used,
        unit=item.unit,
        records=len(inside),
        period=period,
        period_start=period_start,
        limit=limit,
        remaining=remaining,
        percent=_pct(used, limit) if limit is not None else None,
        rolls_off_at=rolls_off,
        cost_by_currency=costs,
        unit_mismatch=mismatch,
    )


def usage_summary_to_dict(s: UsageSummary, tz_name: str) -> dict[str, Any]:
    def local(dt: datetime | None) -> str | None:
        return None if dt is None else dt.astimezone(ZoneInfo(tz_name)).isoformat(timespec="seconds")

    data: dict[str, Any] = {
        "period": s.period,
        "period_start": local(s.period_start),
        "used": decimal_text(s.used),
        "unit": s.unit,
        "records": s.records,
    }
    if s.limit is not None:
        data["limit"] = decimal_text(s.limit)
        data["remaining"] = decimal_text(s.remaining)
        data["used_pct"] = None if s.percent is None else float(s.percent)
    if s.period == "rolling":
        data["rolls_off_at"] = local(s.rolls_off_at)
    if s.cost_by_currency:
        data["cost"] = {k: decimal_text(v) for k, v in sorted(s.cost_by_currency.items())}
    if s.unit_mismatch:
        data["unit_mismatch_records"] = s.unit_mismatch
    return data


def spend_in_currency(
    records: list[UsageRecord],
    currency: str,
    start: datetime,
    end: datetime,
    now: datetime,
    item_id: int | None = None,
) -> Decimal:
    total = ZERO
    start_utc, end_utc, now_utc = to_utc(start), to_utc(end), to_utc(now)
    for r in records:
        if item_id is not None and r.item_id != item_id:
            continue
        if r.cost is None or r.currency != currency:
            continue
        at = to_utc(r.occurred_at)
        if start_utc <= at < end_utc and at <= now_utc:
            total += r.cost
    return total


def budget_status(
    budget: Budget,
    records: list[UsageRecord],
    items_by_id: dict[int, Item],
    now: datetime,
    overall_tz: str,
) -> dict[str, Any]:
    if budget.scope == "item" and budget.item_id in items_by_id:
        tz_name = items_by_id[budget.item_id].timezone
    else:
        tz_name = overall_tz
    start, end = month_bounds(now, tz_name)
    spent = spend_in_currency(
        records, budget.currency, start, end, now, budget.item_id if budget.scope == "item" else None
    )
    percent = _pct(spent, budget.amount) or ZERO
    if percent >= budget.critical_pct:
        level = "exceeded"
    elif percent >= budget.warn_pct:
        level = "warn"
    else:
        level = "ok"
    return {
        "id": budget.id,
        "scope": budget.scope,
        "item_id": budget.item_id,
        "currency": budget.currency,
        "amount": decimal_text(budget.amount),
        "spent": decimal_text(spent),
        "remaining": decimal_text(budget.amount - spent),
        "used_pct": float(percent),
        "warn_pct": decimal_text(budget.warn_pct),
        "critical_pct": decimal_text(budget.critical_pct),
        "level": level,
        "month": start.astimezone(ZoneInfo(tz_name)).strftime("%Y-%m"),
        "timezone": tz_name,
        "month_start": start.isoformat(timespec="seconds"),
        "month_end": end.isoformat(timespec="seconds"),
    }
