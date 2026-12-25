"""Alert evaluation for `quotamorrow check`."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from quotamorrow import formatting as fmt
from quotamorrow.models import Item, to_utc
from quotamorrow.summary import UsageSummary

QUOTA_WARN_PCT = Decimal("80")
QUOTA_CRITICAL_PCT = Decimal("100")

SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}


def _alert(kind: str, severity: str, message: str, **extra: Any) -> dict[str, Any]:
    data = {"kind": kind, "severity": severity, "message": message}
    data.update(extra)
    return data


def evaluate(
    items: list[Item],
    entries: list[dict[str, Any]],
    summaries: dict[int, UsageSummary],
    budgets: list[dict[str, Any]],
    now: datetime,
    days: int,
    include_resets: bool = False,
) -> list[dict[str, Any]]:
    """Return alerts. Empty list means nothing needs attention.

    Routine upcoming free-quota resets are left out unless *include_resets* is
    true, so daily resets do not make a scheduled check exit 1 every day.
    Overdue items, upcoming renewals/ends/expiries, near-limit or exhausted
    quotas and credits, and budget warnings are always reported.
    """
    alerts: list[dict[str, Any]] = []
    horizon = to_utc(now) + timedelta(days=days)
    by_id = {i.id: i for i in items}
    for e in entries:
        item = by_id.get(e["id"])
        ev = e.get("next_event")
        label = f"#{e['id']} {e['provider']} / {e['name']}"
        if ev is not None:
            at = datetime.fromisoformat(ev["at_utc"])
            verb = fmt.EVENT_LABELS.get(ev["kind"], ev["kind"])
            if ev["overdue"]:
                alerts.append(_alert(
                    "overdue", "critical",
                    f"{label}: {verb} {fmt.local_text(datetime.fromisoformat(ev['at']), e['timezone'])} ({ev['countdown']})",
                    item_id=e["id"], event=ev["kind"], at=ev["at"],
                ))
            elif at <= horizon and ev["kind"] != "roll_off" and (include_resets or ev["kind"] != "reset"):
                alerts.append(_alert(
                    "upcoming", "info",
                    f"{label}: {verb} {fmt.local_text(datetime.fromisoformat(ev['at']), e['timezone'])} ({ev['countdown']})",
                    item_id=e["id"], event=ev["kind"], at=ev["at"],
                ))
        if item is None or item.type not in ("free_quota", "credit"):
            continue
        s = summaries.get(item.id)
        if s is None or s.percent is None or s.records == 0:
            continue
        what = "quota" if item.type == "free_quota" else "credit"
        unit = f" {s.unit}" if s.unit else ""
        detail = f"{s.used} of {s.limit}{unit} used ({s.percent}%)"
        if s.percent >= QUOTA_CRITICAL_PCT:
            alerts.append(_alert(
                f"{what}_exhausted", "critical", f"{label}: {what} used up, {detail}",
                item_id=item.id, used_pct=float(s.percent),
            ))
        elif s.percent >= QUOTA_WARN_PCT:
            alerts.append(_alert(
                f"{what}_near_limit", "warning", f"{label}: {what} nearly used, {detail}",
                item_id=item.id, used_pct=float(s.percent),
            ))
    for b in budgets:
        if b["level"] == "ok":
            continue
        if b["scope"] == "overall":
            name = f"overall monthly budget ({b['currency']})"
        else:
            item = by_id.get(b["item_id"])
            name = f"budget for #{b['item_id']}" + (f" {item.provider} / {item.name}" if item else "")
        detail = f"{b['spent']} of {b['amount']} {b['currency']} spent in {b['month']} ({b['used_pct']:.1f}%)"
        if b["level"] == "exceeded":
            alerts.append(_alert("budget_exceeded", "critical", f"{name}: exceeded, {detail}", budget_id=b["id"]))
        else:
            alerts.append(_alert("budget_warn", "warning", f"{name}: warning threshold reached, {detail}", budget_id=b["id"]))
    alerts.sort(key=lambda a: SEVERITY_ORDER.get(a["severity"], 9))
    return alerts


def render_check(alerts: list[dict[str, Any]], now: datetime, days: int) -> str:
    lines = [f"QuotaMorrow check at {now.isoformat(timespec='minutes')}: {len(alerts)} alert(s) (horizon {days} days)"]
    for a in alerts:
        lines.append(f"  [{a['severity']}] {a['message']}")
    return "\n".join(lines)
