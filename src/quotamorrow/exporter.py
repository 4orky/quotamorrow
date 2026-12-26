"""Export the ledger (items, usage summary, budgets) as JSON, CSV or Markdown."""

from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Any

from quotamorrow import formatting as fmt

FORMATS = ("json", "csv", "markdown")

CSV_COLUMNS = [
    "section", "id", "type", "provider", "name", "timezone", "amount", "unit", "currency",
    "used", "remaining", "used_pct", "next_event", "next_at", "countdown",
    "budget_scope", "budget_amount", "spent", "level", "notes",
]


def _md_cell(value: Any) -> str:
    if value is None:
        return ""
    return str(value).replace("|", "\\|").replace("\n", " ")


def _md_table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(_md_cell(c) for c in row) + " |")
    return "\n".join(lines)


def render_json(payload: dict[str, Any], stream: Any = None) -> str:
    """JSON export text; ASCII-escaped when *stream* is a non-UTF-8 stdout."""
    return fmt.dumps(payload, stream) + "\n"


def render_markdown(payload: dict[str, Any]) -> str:
    now = payload["generated_at"]
    out = ["# QuotaMorrow export", "", f"Generated at {now}.", "", "## Items", ""]
    items = payload["items"]
    if items:
        rows = []
        for e in items:
            ev = e.get("next_event")
            u = e.get("usage") or {}
            rows.append([
                e["id"], e["type"], e["provider"], e["name"],
                fmt._amount_from_entry(e),
                f"{u.get('used', '')} {u.get('unit') or ''}".strip() if u else "",
                f"{u.get('remaining', '')} {u.get('unit') or ''}".strip() if u.get("remaining") is not None else "",
                "" if u.get("used_pct") is None else f"{u['used_pct']}%",
                fmt.EVENT_LABELS.get(ev["kind"], ev["kind"]) if ev else ("rolling window" if e.get("next_event_note") else ""),
                fmt.local_text(datetime.fromisoformat(ev["at"]), e["timezone"]) if ev else (
                    fmt.local_text(datetime.fromisoformat(u["rolls_off_at"]), e["timezone"]) if u.get("rolls_off_at") else ""
                ),
                ev["countdown"] if ev else "",
            ])
        out.append(_md_table(
            ["ID", "Type", "Provider", "Name", "Amount", "Used", "Left", "Used %", "Next", "When", "Countdown"], rows
        ))
    else:
        out.append("_No items._")
    out += ["", "## Budgets", ""]
    budgets = payload["budgets"]
    if budgets:
        rows = []
        for b in budgets:
            target = "overall" if b["scope"] == "overall" else f"item #{b['item_id']}"
            rows.append([
                b["id"], target, b["month"], f"{b['spent']} / {b['amount']} {b['currency']}",
                f"{b['used_pct']:.1f}%", f"{b['warn_pct']}% / {b['critical_pct']}%", b["level"],
            ])
        out.append(_md_table(["ID", "Budget", "Month", "Spent", "Used", "Warn / critical", "Level"], rows))
    else:
        out.append("_No budgets._")
    out.append("")
    return "\n".join(out)


def render_csv(payload: dict[str, Any]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for e in payload["items"]:
        ev = e.get("next_event")
        u = e.get("usage") or {}
        writer.writerow({
            "section": "item",
            "id": e["id"],
            "type": e["type"],
            "provider": e["provider"],
            "name": e["name"],
            "timezone": e["timezone"],
            "amount": fmt._amount_from_entry(e),
            "unit": e.get("unit") or "",
            "currency": e.get("currency") or "",
            "used": u.get("used", ""),
            "remaining": "" if u.get("remaining") is None else u.get("remaining"),
            "used_pct": "" if u.get("used_pct") is None else u.get("used_pct"),
            "next_event": ev["kind"] if ev else "",
            "next_at": ev["at"] if ev else (u.get("rolls_off_at") or ""),
            "countdown": ev["countdown"] if ev else "",
            "notes": e.get("notes") or "",
        })
    for b in payload["budgets"]:
        writer.writerow({
            "section": "budget",
            "id": b["id"],
            "currency": b["currency"],
            "spent": b["spent"],
            "budget_scope": b["scope"] if b["scope"] == "overall" else f"item:{b['item_id']}",
            "budget_amount": b["amount"],
            "used_pct": b["used_pct"],
            "level": b["level"],
        })
    return buf.getvalue()


def render(payload: dict[str, Any], fmt_name: str, stream: Any = None) -> str:
    if fmt_name == "json":
        return render_json(payload, stream)
    if fmt_name == "csv":
        return render_csv(payload)
    if fmt_name == "markdown":
        return render_markdown(payload)
    raise ValueError(fmt_name)
