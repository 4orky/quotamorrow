"""Text and JSON rendering for ledger items, status and upcoming events."""

from __future__ import annotations

import json
import unicodedata
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from quotamorrow.cycles import describe_cycle, next_event, previous_cycle
from quotamorrow.models import Item, decimal_text, format_duration, to_utc

# --------------------------------------------------------------------------
# Time helpers
# --------------------------------------------------------------------------


def countdown(target: datetime, now: datetime) -> str:
    """Relative time such as 'in 3d 4h', 'due now' or 'overdue 2d 1h'."""
    delta = to_utc(target) - to_utc(now)
    seconds = int(delta.total_seconds())
    if seconds == 0:
        return "due now"
    past = seconds < 0
    seconds = abs(seconds)
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        text = f"{days}d {hours}h" if hours else f"{days}d"
    elif hours:
        text = f"{hours}h {minutes}m" if minutes else f"{hours}h"
    elif minutes:
        text = f"{minutes}m"
    else:
        text = "<1m"
    return f"overdue {text}" if past else f"in {text}"


def local_iso(dt: datetime | None, tz_name: str) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(ZoneInfo(tz_name)).isoformat(timespec="seconds")


def local_text(dt: datetime | None, tz_name: str) -> str:
    if dt is None:
        return "-"
    local = dt.astimezone(ZoneInfo(tz_name))
    return local.strftime("%Y-%m-%d %H:%M ") + tz_name


# --------------------------------------------------------------------------
# Tables (CJK-aware width)
# --------------------------------------------------------------------------


def display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def pad(text: str, width: int) -> str:
    return text + " " * max(0, width - display_width(text))


def render_table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [display_width(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], display_width(cell))
    lines = ["  ".join(pad(h, widths[i]) for i, h in enumerate(headers)).rstrip()]
    lines.append("  ".join("-" * w for w in widths))
    for row in rows:
        lines.append("  ".join(pad(c, widths[i]) for i, c in enumerate(row)).rstrip())
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Item serialisation
# --------------------------------------------------------------------------


def cycle_to_dict(item: Item) -> dict[str, Any] | None:
    if item.cycle_kind is None:
        return None
    data: dict[str, Any] = {"kind": item.cycle_kind, "description": describe_cycle(item)}
    if item.cycle_kind in ("daily", "weekly", "monthly"):
        data["at"] = item.cycle_at.strftime("%H:%M") if item.cycle_at else "00:00"
    if item.cycle_kind == "weekly":
        data["weekday"] = item.cycle_weekday
    if item.cycle_kind == "monthly":
        data["day"] = item.cycle_day
    if item.cycle_kind == "interval":
        data["every"] = format_duration(item.cycle_every) if item.cycle_every else None
        data["anchor"] = local_iso(item.cycle_anchor, item.timezone)
    if item.cycle_kind == "rolling":
        data["window"] = format_duration(item.cycle_window) if item.cycle_window else None
    return data


def item_to_dict(item: Item) -> dict[str, Any]:
    tz = item.timezone
    data: dict[str, Any] = {
        "id": item.id,
        "type": item.type,
        "provider": item.provider,
        "name": item.name,
        "timezone": tz,
    }
    if item.type == "subscription":
        data.update(
            price=decimal_text(item.price),
            currency=item.currency,
            auto_renew=item.auto_renew,
            next_due=local_iso(item.next_due, tz),
            cycle=cycle_to_dict(item),
        )
    elif item.type == "credit":
        data.update(
            amount=decimal_text(item.amount),
            unit=item.unit,
            expires_at=local_iso(item.expires_at, tz),
        )
    elif item.type == "free_quota":
        data.update(
            limit=decimal_text(item.limit_amount),
            unit=item.unit,
            reset_rule=cycle_to_dict(item),
        )
    elif item.type == "api_key":
        data.update(expires_at=local_iso(item.expires_at, tz))
    data["notes"] = item.notes
    data["created_at"] = local_iso(item.created_at, tz)
    data["updated_at"] = local_iso(item.updated_at, tz)
    return data


def dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def amount_text(item: Item) -> str:
    if item.type == "subscription":
        if item.price is None:
            return "-"
        return f"{decimal_text(item.price)} {item.currency or ''}".strip()
    if item.type == "credit":
        return f"{decimal_text(item.amount)} {item.unit or ''}".strip()
    if item.type == "free_quota":
        return f"{decimal_text(item.limit_amount)} {item.unit or ''}".strip()
    return "-"


def schedule_text(item: Item) -> str:
    if item.type in ("credit", "api_key"):
        return "expires " + local_text(item.expires_at, item.timezone) if item.expires_at else "-"
    parts = []
    if item.cycle_kind:
        parts.append(describe_cycle(item))
    if item.type == "subscription" and item.next_due is not None:
        parts.append("due " + local_text(item.next_due, item.timezone))
    return "; ".join(parts) if parts else "-"


def render_list(items: list[Item]) -> str:
    if not items:
        return "No items yet. Add one with: quotamorrow add <type> --provider ... --name ..."
    rows = [
        [str(i.id), i.type, i.provider, i.name, amount_text(i), schedule_text(i)]
        for i in items
    ]
    return render_table(["ID", "TYPE", "PROVIDER", "NAME", "AMOUNT", "SCHEDULE"], rows)


def render_show(item: Item) -> str:
    data = item_to_dict(item)
    lines = []
    for key, value in data.items():
        if isinstance(value, dict):
            value = value.get("description", json.dumps(value, ensure_ascii=False))
        if value is None:
            continue
        if isinstance(value, bool):
            value = "yes" if value else "no"
        lines.append(f"{key + ':':<12} {value}")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Status and upcoming
# --------------------------------------------------------------------------

EVENT_LABELS = {"renewal": "renews", "end": "ends", "expiry": "expires", "reset": "resets"}


def status_entry(item: Item, now: datetime) -> dict[str, Any]:
    event = next_event(item, now)
    entry = item_to_dict(item)
    if event is None:
        entry["next_event"] = None
        if item.cycle_kind == "rolling":
            window = format_duration(item.cycle_window) if item.cycle_window else "?"
            entry["next_event_note"] = (
                f"rolling {window} window: no fixed reset; capacity frees as usage ages out"
            )
    else:
        kind, at = event
        entry["next_event"] = {
            "kind": kind,
            "at": local_iso(at, item.timezone),
            "at_utc": to_utc(at).isoformat(timespec="seconds"),
            "in_seconds": int((to_utc(at) - to_utc(now)).total_seconds()),
            "countdown": countdown(at, now),
            "overdue": to_utc(at) < to_utc(now),
        }
    if item.type == "free_quota" and item.cycle_kind != "rolling":
        prev = previous_cycle(item, now)
        entry["last_reset"] = local_iso(prev, item.timezone)
    return entry


def _sort_key(entry: dict[str, Any]) -> tuple[int, str, int]:
    ev = entry.get("next_event")
    if ev is None:
        return (1, "", entry["id"] or 0)
    return (0, ev["at_utc"], entry["id"] or 0)


def build_status(items: list[Item], now: datetime) -> list[dict[str, Any]]:
    return sorted((status_entry(i, now) for i in items), key=_sort_key)


def render_status(entries: list[dict[str, Any]], now: datetime) -> str:
    if not entries:
        return "Ledger is empty. Add one with: quotamorrow add <type> --provider ... --name ..."
    rows = []
    for e in entries:
        ev = e.get("next_event")
        if ev is None:
            label = "rolling window" if e.get("next_event_note") else "-"
            when, left = "-", "-"
        else:
            label = EVENT_LABELS.get(ev["kind"], ev["kind"])
            when = local_text(datetime.fromisoformat(ev["at"]), e["timezone"])
            left = ev["countdown"]
        amount = _amount_from_entry(e)
        rows.append([str(e["id"]), e["type"], e["provider"], e["name"], amount, label, when, left])
    header = f"QuotaMorrow status at {now.isoformat(timespec='minutes')} ({len(entries)} items)"
    return header + "\n\n" + render_table(
        ["ID", "TYPE", "PROVIDER", "NAME", "AMOUNT", "NEXT", "WHEN", "COUNTDOWN"], rows
    )


def _amount_from_entry(e: dict[str, Any]) -> str:
    if e["type"] == "subscription":
        return f"{e.get('price')} {e.get('currency') or ''}".strip() if e.get("price") is not None else "-"
    if e["type"] == "credit":
        return f"{e.get('amount')} {e.get('unit') or ''}".strip()
    if e["type"] == "free_quota":
        return f"limit {e.get('limit')} {e.get('unit') or ''}".strip()
    return "-"


def build_upcoming(items: list[Item], now: datetime, days: int) -> list[dict[str, Any]]:
    """Events from now until now + days, plus overdue one-off events, sorted by time."""
    horizon = to_utc(now) + timedelta(days=days)
    result = []
    for item in items:
        entry = status_entry(item, now)
        ev = entry.get("next_event")
        if ev is None:
            continue
        if datetime.fromisoformat(ev["at_utc"]) <= horizon:
            result.append(entry)
    result.sort(key=lambda e: (e["next_event"]["at_utc"], e["id"] or 0))
    return result


def render_upcoming(entries: list[dict[str, Any]], now: datetime, days: int) -> str:
    header = f"Upcoming within {days} days (as of {now.isoformat(timespec='minutes')})"
    if not entries:
        return header + "\n\nNothing upcoming."
    rows = []
    for e in entries:
        ev = e["next_event"]
        rows.append([
            local_text(datetime.fromisoformat(ev["at"]), e["timezone"]),
            ev["countdown"],
            EVENT_LABELS.get(ev["kind"], ev["kind"]),
            str(e["id"]),
            e["type"],
            e["provider"],
            e["name"],
        ])
    return header + "\n\n" + render_table(
        ["WHEN", "COUNTDOWN", "EVENT", "ID", "TYPE", "PROVIDER", "NAME"], rows
    )
