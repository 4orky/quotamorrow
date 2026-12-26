"""Command-line interface for QuotaMorrow."""

from __future__ import annotations

import argparse
import os
from decimal import Decimal
from pathlib import Path
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from typing import Sequence

from quotamorrow import __version__
from quotamorrow import db
from quotamorrow import formatting as fmt
from quotamorrow.models import (
    CYCLE_KINDS,
    ITEM_TYPES,
    Item,
    ValidationError,
    normalize_type,
    parse_bool,
    parse_decimal,
    parse_duration,
    parse_hhmm,
    parse_user_datetime,
    parse_weekday,
    system_timezone_name,
    validate_timezone,
)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2

TYPE_CHOICES = sorted(set(ITEM_TYPES) | {t.replace("_", "-") for t in ITEM_TYPES})


def _type_arg(text: str) -> str:
    try:
        return normalize_type(text)
    except ValidationError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def add_item_options(p: argparse.ArgumentParser, *, editing: bool) -> None:
    req = "required" if not editing else "omit to keep"
    p.add_argument("--provider", help=f"service provider ({req})")
    p.add_argument("--name", help=f"name or label; never an API key ({req})")
    p.add_argument("--timezone", "--tz", dest="timezone", help="IANA time zone (default: system zone, else UTC)")
    p.add_argument("--notes", help="free-form notes; never an API key")
    p.add_argument("--price", help="subscription price per billing cycle")
    p.add_argument("--currency", help="3-letter currency code, e.g. USD")
    p.add_argument("--auto-renew", dest="auto_renew", metavar="yes|no", help="subscription renews automatically (default yes)")
    p.add_argument("--next-due", dest="next_due", metavar="WHEN", help="subscription next renewal/end (YYYY-MM-DD or ISO)")
    p.add_argument("--amount", help="credit amount")
    p.add_argument("--unit", help="unit for a credit or free quota, e.g. USD, credits, requests, tokens")
    p.add_argument("--limit", dest="limit_amount", help="free quota limit per reset period")
    p.add_argument("--expires", dest="expires_at", metavar="WHEN", help="credit / API key expiry (a bare date means end of that day)")
    cyc = p.add_argument_group("cycle (subscription billing cycle or free_quota reset rule)")
    cyc.add_argument("--cycle", dest="cycle_kind", choices=CYCLE_KINDS, help="cycle kind")
    cyc.add_argument("--at", dest="cycle_at", metavar="HH:MM", help="time of day for daily/weekly/monthly (default 00:00)")
    cyc.add_argument("--weekday", dest="cycle_weekday", metavar="DAY", help="weekday for weekly, e.g. mon")
    cyc.add_argument("--day", dest="cycle_day", type=int, metavar="1-31", help="day of month for monthly")
    cyc.add_argument("--every", dest="cycle_every", metavar="DUR", help="interval length, e.g. 12h, 3d")
    cyc.add_argument("--anchor", dest="cycle_anchor", metavar="WHEN", help="interval anchor timestamp")
    cyc.add_argument("--window", dest="cycle_window", metavar="DUR", help="rolling window length, e.g. 5h, 7d")
    if editing:
        p.add_argument("--clear", action="append", default=[], metavar="FIELD",
                       help="clear an optional field (repeatable), e.g. --clear notes")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="quotamorrow",
        description="QuotaMorrow: local-first ledger for AI API subscriptions, "
        "credits, free quotas and key expiry dates. Know what's left. Know what's next.",
    )
    parser.add_argument("--version", action="version", version=f"quotamorrow {__version__}")
    parser.add_argument("--db", metavar="PATH", help="ledger database path (default: QUOTAMORROW_DB or the user data dir)")
    parser.add_argument("--now", metavar="WHEN", help=argparse.SUPPRESS)  # fixed clock for reproducible demos/tests
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p_add = sub.add_parser("add", help="add an item")
    p_add.add_argument("type", type=_type_arg, choices=None, metavar="TYPE", help=", ".join(ITEM_TYPES))
    add_item_options(p_add, editing=False)

    p_list = sub.add_parser("list", help="list items")
    p_list.add_argument("--type", type=_type_arg, metavar="TYPE", help="filter by type")
    p_list.add_argument("--json", action="store_true", help="JSON output")

    p_show = sub.add_parser("show", help="show one item")
    p_show.add_argument("id", type=int)
    p_show.add_argument("--json", action="store_true", help="JSON output")

    p_edit = sub.add_parser("edit", help="edit an item")
    p_edit.add_argument("id", type=int)
    add_item_options(p_edit, editing=True)

    p_rm = sub.add_parser("remove", help="remove an item")
    p_rm.add_argument("id", type=int)
    p_rm.add_argument("--yes", "-y", action="store_true", help="do not ask for confirmation")

    p_status = sub.add_parser("status", help="overview of every item with its next renewal, expiry or reset")
    p_status.add_argument("--type", type=_type_arg, metavar="TYPE", help="filter by type")
    p_status.add_argument("--json", action="store_true", help="JSON output")

    p_up = sub.add_parser("upcoming", help="events in the next N days, sorted by time")
    p_up.add_argument("--days", type=int, default=14, help="horizon in days (default 14)")
    p_up.add_argument("--type", type=_type_arg, metavar="TYPE", help="filter by type")
    p_up.add_argument("--json", action="store_true", help="JSON output")

    p_usage = sub.add_parser("usage", help="record, list and import usage")
    usage_sub = p_usage.add_subparsers(dest="usage_command", metavar="USAGE_COMMAND")
    p_uadd = usage_sub.add_parser("add", help="record usage for an item")
    p_uadd.add_argument("--item", required=True, help="item id, unique name, or provider/name")
    p_uadd.add_argument("--amount", required=True, help="amount used, in the item's unit")
    p_uadd.add_argument("--unit", help="unit (default: the item's unit)")
    p_uadd.add_argument("--cost", help="money spent")
    p_uadd.add_argument("--currency", help="3-letter currency of --cost")
    p_uadd.add_argument("--at", metavar="WHEN", help="when it happened (default: now)")
    p_uadd.add_argument("--source", choices=("manual", "import", "estimated"), default="manual")
    p_uadd.add_argument("--notes", help="free-form notes; never an API key")

    p_ulist = usage_sub.add_parser("list", help="list usage records")
    p_ulist.add_argument("--item", help="filter by item id, unique name, or provider/name")
    p_ulist.add_argument("--since", metavar="WHEN", help="include records at or after this time")
    p_ulist.add_argument("--until", metavar="WHEN", help="include records up to this time (a bare date includes that day)")
    p_ulist.add_argument("--json", action="store_true")

    p_uimp = usage_sub.add_parser("import", help="import usage from a CSV or JSON file")
    p_uimp.add_argument("file")
    p_uimp.add_argument("--format", choices=("auto", "csv", "json"), default="auto")
    p_uimp.add_argument("--map", action="append", default=[], metavar="FIELD=COLUMN",
                        help="map a field to a column/key (repeatable): item, amount, unit, cost, currency, at, source, notes, id")
    p_uimp.add_argument("--item", help="default item when the file has no item column")
    for col in ("item", "amount", "unit", "cost", "currency", "at", "source", "notes", "id"):
        p_uimp.add_argument(f"--{col}-column", dest=f"{col}_column", metavar="COLUMN", help=f"column for {col}")
    p_uimp.add_argument("--dry-run", action="store_true", help="preview inserts and duplicates without writing")

    p_budget = sub.add_parser("budget", help="monthly budgets")
    budget_sub = p_budget.add_subparsers(dest="budget_command", metavar="BUDGET_COMMAND")
    p_bset = budget_sub.add_parser("set", help="set an overall or per-item monthly budget")
    p_bset.add_argument("--overall", action="store_true", help="overall monthly budget for a currency")
    p_bset.add_argument("--item", help="per-item monthly budget")
    p_bset.add_argument("--amount", help="budget amount")
    p_bset.add_argument("--currency", help="3-letter currency code")
    p_bset.add_argument("--warn", help="warn threshold percent (default 80)")
    p_bset.add_argument("--critical", help="critical threshold percent (default 100)")
    p_blist = budget_sub.add_parser("list", help="list budgets with current-month spending")
    p_blist.add_argument("--json", action="store_true")
    p_brm = budget_sub.add_parser("remove", help="remove a budget")
    p_brm.add_argument("id", nargs="?", type=int, help="budget id")
    p_brm.add_argument("--overall", action="store_true")
    p_brm.add_argument("--currency")
    p_brm.add_argument("--item")

    p_check = sub.add_parser("check", help="exit 1 if anything needs attention, else exit 0 (text output is empty then; --json always prints JSON)")
    p_check.add_argument("--days", type=int, default=7, help="upcoming horizon in days (default 7)")
    p_check.add_argument("--json", action="store_true")
    p_check.add_argument(
        "--include-resets", action="store_true",
        help="also report upcoming free-quota resets (excluded by default)",
    )

    p_export = sub.add_parser("export", help="export items, usage summary and budgets")
    p_export.add_argument("--format", choices=("json", "csv", "markdown"), default="json")
    p_export.add_argument("--output", "-o", metavar="PATH", help="write to a file instead of stdout")

    sub.add_parser("demo", help="run a demonstration with built-in dummy data (never touches your ledger)")
    return parser


def parse_now(text: str | None) -> datetime:
    if text is None:
        return datetime.now(timezone.utc)
    raw = text.strip()
    iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError as exc:
        raise ValidationError(f"invalid --now {text!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


# --------------------------------------------------------------------------
# Building items from CLI options
# --------------------------------------------------------------------------

_TEXT_FIELDS = ("provider", "name", "notes", "currency", "unit")
_CLEARABLE = {
    "notes", "price", "currency", "next-due", "unit", "amount", "limit", "expires",
    "cycle", "cycle-at", "cycle-weekday", "cycle-day", "cycle-every", "cycle-anchor", "cycle-window",
}
_CLEAR_ATTR = {
    "notes": "notes", "price": "price", "currency": "currency", "next-due": "next_due",
    "unit": "unit", "amount": "amount", "limit": "limit_amount", "expires": "expires_at",
    "cycle": "cycle_kind", "cycle-at": "cycle_at", "cycle-weekday": "cycle_weekday",
    "cycle-day": "cycle_day", "cycle-every": "cycle_every", "cycle-anchor": "cycle_anchor",
    "cycle-window": "cycle_window",
}


def apply_options(item: Item, args: argparse.Namespace) -> Item:
    """Apply provided CLI options onto *item* (in place)."""
    tz_opt = getattr(args, "timezone", None)
    if tz_opt is not None:
        item.timezone = validate_timezone(tz_opt)

    for name in _TEXT_FIELDS:
        value = getattr(args, name, None)
        if value is not None:
            setattr(item, name, value)

    for name in ("price", "amount", "limit_amount"):
        value = getattr(args, name, None)
        if value is not None:
            setattr(item, name, parse_decimal(value, name.replace("limit_amount", "limit")))

    if getattr(args, "auto_renew", None) is not None:
        item.auto_renew = parse_bool(args.auto_renew)
    if getattr(args, "next_due", None) is not None:
        item.next_due = parse_user_datetime(args.next_due, item.timezone)
    if getattr(args, "expires_at", None) is not None:
        item.expires_at = parse_user_datetime(args.expires_at, item.timezone, date_only_end_of_day=True)

    new_kind = getattr(args, "cycle_kind", None)
    if new_kind is not None and new_kind != item.cycle_kind:
        # Switching cycle kind drops the old kind's parameters.
        for attr in ("cycle_at", "cycle_weekday", "cycle_day", "cycle_every", "cycle_anchor", "cycle_window"):
            setattr(item, attr, None)
        item.cycle_kind = new_kind
    if getattr(args, "cycle_at", None) is not None:
        item.cycle_at = parse_hhmm(args.cycle_at)
    if getattr(args, "cycle_weekday", None) is not None:
        item.cycle_weekday = parse_weekday(args.cycle_weekday)
    if getattr(args, "cycle_day", None) is not None:
        item.cycle_day = args.cycle_day
    if getattr(args, "cycle_every", None) is not None:
        item.cycle_every = parse_duration(args.cycle_every, allowed_units="hdw")
    if getattr(args, "cycle_anchor", None) is not None:
        item.cycle_anchor = parse_user_datetime(args.cycle_anchor, item.timezone)
    if getattr(args, "cycle_window", None) is not None:
        item.cycle_window = parse_duration(args.cycle_window, allowed_units="mhdw")

    for raw in getattr(args, "clear", []) or []:
        key = raw.strip().lower().replace("_", "-")
        if key not in _CLEARABLE:
            raise ValidationError(f"cannot clear {raw!r}; clearable: {', '.join(sorted(_CLEARABLE))}")
        attr = _CLEAR_ATTR[key]
        setattr(item, attr, None)
        if key == "cycle":
            for other in ("cycle_at", "cycle_weekday", "cycle_day", "cycle_every", "cycle_anchor", "cycle_window"):
                setattr(item, other, None)
    return item


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------


def cmd_add(conn: sqlite3.Connection, args: argparse.Namespace, out) -> int:
    item = Item(type=args.type, provider=args.provider or "", name=args.name or "", timezone=system_timezone_name())
    if not args.provider:
        raise ValidationError("--provider is required")
    if not args.name:
        raise ValidationError("--name is required")
    apply_options(item, args)
    saved = db.add_item(conn, item)
    print(f"Added {saved.type} #{saved.id}: {saved.provider} / {saved.name}", file=out)
    return EXIT_OK


def cmd_list(conn: sqlite3.Connection, args: argparse.Namespace, out) -> int:
    items = db.list_items(conn, args.type)
    if args.json:
        print(fmt.dumps([fmt.item_to_dict(i) for i in items], out), file=out)
    else:
        print(fmt.render_list(items), file=out)
    return EXIT_OK


def cmd_show(conn: sqlite3.Connection, args: argparse.Namespace, out) -> int:
    item = db.get_item(conn, args.id)
    print(fmt.dumps(fmt.item_to_dict(item), out) if args.json else fmt.render_show(item), file=out)
    return EXIT_OK


def cmd_edit(conn: sqlite3.Connection, args: argparse.Namespace, out) -> int:
    item = db.get_item(conn, args.id)
    before = fmt.item_to_dict(item)
    apply_options(item, args)
    saved = db.update_item(conn, item)
    after = fmt.item_to_dict(saved)
    changed = [k for k in after if k not in ("updated_at",) and before.get(k) != after.get(k)]
    if changed:
        print(f"Updated {saved.type} #{saved.id}: {', '.join(changed)}", file=out)
    else:
        print(f"No changes to {saved.type} #{saved.id}", file=out)
    return EXIT_OK


def cmd_remove(conn: sqlite3.Connection, args: argparse.Namespace, out, stdin) -> int:
    item = db.get_item(conn, args.id)
    if not args.yes:
        if not stdin.isatty():
            raise ValidationError("refusing to remove without --yes when input is not a terminal")
        answer = input(f"Remove {item.type} #{item.id} ({item.provider} / {item.name})? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            print("Not removed.", file=out)
            return EXIT_OK
    db.delete_item(conn, item.id)
    print(f"Removed {item.type} #{item.id}: {item.provider} / {item.name}", file=out)
    return EXIT_OK


def cmd_status(conn: sqlite3.Connection, args: argparse.Namespace, out, now: datetime) -> int:
    _, entries, _, budgets = build_ledger_view(conn, now, args.type)
    if args.type is not None:
        budgets = [b for b in budgets if b["scope"] == "item" and any(e["id"] == b["item_id"] for e in entries)]
    shown = {e["id"] for e in entries}
    mismatches = [m for m in legacy_unit_mismatches(db.list_items(conn), db.list_usage(conn)) if m["item_id"] in shown]
    if args.json:
        payload = {
            "generated_at": now.isoformat(timespec="seconds"),
            "items": entries,
            "budgets": budgets,
        }
        if mismatches:
            payload["warnings"] = mismatches
        print(fmt.dumps(payload, out), file=out)
    else:
        text = fmt.render_status_m2(entries, budgets, now.astimezone(), _items_by_id(conn))
        if mismatches:
            text += "\n\nWarnings:\n" + "\n".join(f"  [warning] {m['message']}" for m in mismatches)
        print(text, file=out)
    return EXIT_OK


def cmd_upcoming(conn: sqlite3.Connection, args: argparse.Namespace, out, now: datetime) -> int:
    if args.days < 0:
        raise ValidationError("--days must be 0 or greater")
    entries = fmt.build_upcoming(db.list_items(conn, args.type), now, args.days)
    if args.json:
        print(fmt.dumps({"generated_at": now.isoformat(timespec="seconds"), "days": args.days, "events": entries}, out), file=out)
    else:
        print(fmt.render_upcoming(entries, now.astimezone(), args.days), file=out)
    return EXIT_OK



# --------------------------------------------------------------------------
# M2: usage, budgets, check, export, demo
# --------------------------------------------------------------------------


def _resolve_item_ref(conn: sqlite3.Connection, ref: str):
    from quotamorrow.importer import ItemResolver

    return ItemResolver(db.list_items(conn)).resolve(ref, 0)


def _items_by_id(conn: sqlite3.Connection) -> dict:
    return {i.id: i for i in db.list_items(conn)}



def units_conflict(item_unit: str | None, record_unit: str | None) -> bool:
    """True when both units are set and differ (case-insensitive, trimmed)."""
    if not item_unit or not item_unit.strip() or not record_unit or not record_unit.strip():
        return False
    return item_unit.strip().lower() != record_unit.strip().lower()


def check_usage_unit(item, unit: str | None, where: str) -> None:
    if units_conflict(item.unit, unit):
        raise ValidationError(
            f"{where}: unit {unit!r} does not match item #{item.id} ({item.provider} / {item.name}), "
            f"whose unit is {item.unit!r}; record the usage in {item.unit!r} or omit --unit"
        )


def legacy_unit_mismatches(items, records) -> list[dict]:
    """Usage rows already stored whose unit differs from their item's unit."""
    by_id = {i.id: i for i in items}
    grouped: dict[int, list] = {}
    for r in records:
        item = by_id.get(r.item_id)
        if item is None or item.type not in ("free_quota", "credit"):
            continue
        if units_conflict(item.unit, r.unit):
            grouped.setdefault(item.id, []).append(r)
    result = []
    for item_id, rows in sorted(grouped.items()):
        item = by_id[item_id]
        units = sorted({(r.unit or "") for r in rows})
        ids = sorted(r.id for r in rows if r.id is not None)
        n = len(rows)
        result.append({
            "kind": "unit_mismatch",
            "item_id": item_id,
            "item_unit": item.unit,
            "record_units": units,
            "records": n,
            "usage_ids": ids,
            "message": (
                f"#{item_id} {item.provider} / {item.name}: {n} stored usage record(s) "
                f"(usage id {', '.join(str(i) for i in ids)}) use unit {', '.join(repr(u) for u in units)} "
                f"but the item's unit is {item.unit!r}; they are excluded from the used/remaining balance "
                f"and need correction. Inspect them with: quotamorrow usage list --item {item_id}"
            ),
        })
    return result


def cmd_usage_add(conn, args, out, now: datetime) -> int:
    from quotamorrow.models import UsageRecord

    item = _resolve_item_ref(conn, args.item)
    if args.amount is None:
        raise ValidationError("--amount is required")
    if args.at:
        occurred = parse_user_datetime(args.at, item.timezone)
    else:
        occurred = now
    unit = args.unit if args.unit is not None else item.unit
    record = UsageRecord(
        item_id=item.id,
        amount=parse_decimal(args.amount, "amount"),
        unit=unit,
        cost=parse_decimal(args.cost, "cost") if args.cost is not None else None,
        currency=args.currency,
        occurred_at=occurred,
        source=args.source or "manual",
        notes=args.notes,
    )
    # Validate first so the secret guard runs before any message echoes the unit.
    from quotamorrow.models import validate_usage

    validate_usage(record)
    check_usage_unit(item, record.unit, "usage")
    saved = db.insert_usage(conn, record)
    if saved is None:
        print("Duplicate usage record skipped.", file=out)
        return EXIT_OK
    when = fmt.local_text(saved.occurred_at, item.timezone)
    print(
        f"Recorded usage #{saved.id} for item #{item.id} ({item.provider} / {item.name}): "
        f"{saved.amount} {saved.unit or ''}".rstrip() + f" at {when}",
        file=out,
    )
    return EXIT_OK


def _usage_bound(text: str | None, *, end: bool) -> datetime | None:
    if text is None:
        return None
    tz = system_timezone_name()
    dt = parse_user_datetime(text, tz, date_only_end_of_day=end)
    if end and len(text.strip()) == 10:
        # until is exclusive internally; a bare end date includes that whole day.
        dt = dt + timedelta(seconds=1)
    return dt


def cmd_usage_list(conn, args, out) -> int:
    item_id = None
    if args.item is not None:
        item_id = _resolve_item_ref(conn, args.item).id
    since = _usage_bound(args.since, end=False)
    until = _usage_bound(args.until, end=True)
    records = db.list_usage(conn, item_id=item_id, since=since, until=until)
    items = _items_by_id(conn)
    if args.json:
        print(fmt.dumps([fmt.usage_to_dict(r, items.get(r.item_id)) for r in records], out), file=out)
    else:
        print(fmt.render_usage_list(records, items), file=out)
    return EXIT_OK


def cmd_usage_import(conn, args, out) -> int:
    from quotamorrow import importer

    path = Path(args.file).expanduser()
    if not path.is_file():
        raise ValidationError(f"file not found: {args.file}")
    mapping = importer.parse_map(args.map)
    for field_name, column in (
        ("item", args.item_column), ("amount", args.amount_column), ("unit", args.unit_column),
        ("cost", args.cost_column), ("currency", args.currency_column), ("at", args.at_column),
        ("source", args.source_column), ("notes", args.notes_column), ("id", args.id_column),
    ):
        if column:
            mapping[field_name] = column
    stored = db.list_usage(conn)
    existing = {r.dedupe_key for r in stored if r.dedupe_key}
    existing_records = {r.dedupe_key: r for r in stored if r.dedupe_key}
    items = db.list_items(conn)
    plan = importer.build_plan(
        path, items, existing,
        fmt=args.format, mapping=mapping, default_item=args.item,
        existing_records=existing_records,
    )
    by_id = {i.id: i for i in items}
    for row in plan.to_insert:
        item = by_id.get(row.record.item_id)
        if item is not None and units_conflict(item.unit, row.record.unit):
            raise ValidationError(
                f"row {row.line}: unit {row.record.unit!r} does not match item #{item.id} "
                f"({item.provider} / {item.name}), whose unit is {item.unit!r}; nothing was imported"
            )
    if plan.conflicts:
        lines = [f"import conflict: {len(plan.conflicts)} external id conflict(s); nothing was imported"]
        for c in plan.conflicts:
            lines.append(f"  {c}")
        raise ValidationError("\n".join(lines))
    inserted = 0
    if not args.dry_run:
        with conn:
            for row in plan.to_insert:
                if db.insert_usage(conn, row.record, commit=False) is not None:
                    inserted += 1
    verb = "would insert" if args.dry_run else "inserted"
    count = len(plan.to_insert) if args.dry_run else inserted
    prefix = "Dry run: " if args.dry_run else ""
    print(
        f"{prefix}{len(plan.rows)} row(s) read from {path.name}: {verb} {count}, "
        f"skipped {len(plan.duplicates)} duplicate(s)",
        file=out,
    )
    if args.dry_run and plan.rows:
        items = _items_by_id(conn)
        preview = [r.record for r in plan.rows[:20]]
        print(fmt.render_usage_list(preview, items), file=out)
        for r in plan.rows[:20]:
            pass
        flags = ", ".join(
            f"row {r.line}: {'duplicate' if r.duplicate else 'new'}" for r in plan.rows[:20]
        )
        print(flags, file=out)
    return EXIT_OK


def cmd_budget_set(conn, args, out) -> int:
    from quotamorrow.models import Budget

    if bool(args.overall) == (args.item is not None):
        raise ValidationError("choose exactly one of --overall or --item ID")
    if args.amount is None:
        raise ValidationError("--amount is required")
    if args.currency is None:
        raise ValidationError("--currency is required")
    item_id = None
    if args.item is not None:
        item_id = _resolve_item_ref(conn, args.item).id
    budget = Budget(
        scope="overall" if args.overall else "item",
        item_id=item_id,
        currency=args.currency,
        amount=parse_decimal(args.amount, "amount"),
        warn_pct=parse_decimal(args.warn, "warn") if args.warn is not None else Decimal("80"),
        critical_pct=parse_decimal(args.critical, "critical") if args.critical is not None else Decimal("100"),
    )
    saved, created = db.set_budget(conn, budget)
    action = "Set" if created else "Updated"
    target = "overall" if saved.scope == "overall" else f"item #{saved.item_id}"
    print(
        f"{action} budget #{saved.id} ({target}): {saved.amount} {saved.currency} per month, "
        f"warn at {saved.warn_pct}%, critical at {saved.critical_pct}%",
        file=out,
    )
    return EXIT_OK


def _budget_statuses(conn, now: datetime) -> list[dict]:
    from quotamorrow.summary import budget_status

    items = _items_by_id(conn)
    records = db.list_usage(conn)
    tz = system_timezone_name()
    return [budget_status(b, records, items, now, tz) for b in db.list_budgets(conn)]


def cmd_budget_list(conn, args, out, now: datetime) -> int:
    statuses = _budget_statuses(conn, now)
    if args.json:
        print(fmt.dumps(statuses, out), file=out)
    else:
        print(fmt.render_budgets(statuses, _items_by_id(conn)), file=out)
    return EXIT_OK


def cmd_budget_remove(conn, args, out) -> int:
    if args.id is not None:
        budget = db.delete_budget(conn, args.id)
    elif args.overall:
        if not args.currency:
            raise ValidationError("--overall removal needs --currency")
        match = [b for b in db.list_budgets(conn) if b.scope == "overall" and b.currency == args.currency.upper()]
        if not match:
            raise db.LedgerError(f"no overall budget in {args.currency.upper()}")
        budget = db.delete_budget(conn, match[0].id)
    elif args.item is not None:
        item_id = _resolve_item_ref(conn, args.item).id
        match = [b for b in db.list_budgets(conn) if b.scope == "item" and b.item_id == item_id]
        if not match:
            raise db.LedgerError(f"no budget for item #{item_id}")
        budget = db.delete_budget(conn, match[0].id)
    else:
        raise ValidationError("specify a budget id, --overall --currency, or --item")
    print(f"Removed budget #{budget.id}", file=out)
    return EXIT_OK


def build_ledger_view(conn, now: datetime, item_type: str | None = None):
    """Status entries enriched with usage and budgets."""
    from quotamorrow.summary import summarize_usage, usage_summary_to_dict

    items = db.list_items(conn, item_type)
    all_items = db.list_items(conn)
    records = db.list_usage(conn)
    entries = fmt.build_status(items, now)
    summaries = {}
    by_id = {i.id: i for i in all_items}
    budgets = _budget_statuses(conn, now)
    per_item_budget = {b["item_id"]: b for b in budgets if b["scope"] == "item"}
    for e in entries:
        item = by_id[e["id"]]
        s = summarize_usage(item, records, now)
        summaries[item.id] = s
        e["usage"] = usage_summary_to_dict(s, item.timezone)
        if s.rolls_off_at is not None:
            at = s.rolls_off_at
            e["next_event"] = {
                "kind": "roll_off",
                "at": fmt.local_iso(at, item.timezone),
                "at_utc": at.astimezone(timezone.utc).isoformat(timespec="seconds"),
                "in_seconds": int((at - now.astimezone(timezone.utc)).total_seconds()),
                "countdown": fmt.countdown(at, now),
                "overdue": False,
            }
            e.pop("next_event_note", None)
        if item.id in per_item_budget:
            b = per_item_budget[item.id]
            e["budget"] = {"amount": b["amount"], "currency": b["currency"], "spent": b["spent"],
                           "used_pct": b["used_pct"], "level": b["level"]}
    entries.sort(key=fmt._sort_key)
    return all_items, entries, summaries, budgets


def cmd_check(conn, args, out, now: datetime) -> int:
    from quotamorrow import alerts as alerts_mod

    if args.days < 0:
        raise ValidationError("--days must be 0 or greater")
    items, entries, summaries, budgets = build_ledger_view(conn, now)
    found = alerts_mod.evaluate(
        items, entries, summaries, budgets, now, args.days, include_resets=args.include_resets
    )
    for m in legacy_unit_mismatches(items, db.list_usage(conn)):
        found.append({
            "kind": "unit_mismatch",
            "severity": "warning",
            "message": m["message"],
            "item_id": m["item_id"],
            "records": m["records"],
            "usage_ids": m["usage_ids"],
            "item_unit": m["item_unit"],
            "record_units": m["record_units"],
        })
    if args.json:
        print(fmt.dumps({
            "generated_at": now.isoformat(timespec="seconds"),
            "days": args.days,
            "include_resets": args.include_resets,
            "needs_attention": bool(found),
            "alerts": found,
        }, out), file=out)
    elif found:
        print(alerts_mod.render_check(found, now.astimezone(), args.days), file=out)
    return EXIT_ERROR if found else EXIT_OK


def export_payload(conn, now: datetime) -> dict:
    items, entries, summaries, budgets = build_ledger_view(conn, now)
    return {
        "generated_at": now.isoformat(timespec="seconds"),
        "items": entries,
        "budgets": budgets,
        "usage_records": len(db.list_usage(conn)),
    }


SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


def _resolved(path: Path) -> str:
    """Absolute path with symlinks resolved, including in parent directories."""
    return os.path.normcase(os.path.realpath(os.path.abspath(os.path.expanduser(str(path)))))


def _same_file(a: Path, b: Path) -> bool:
    try:
        if os.path.lexists(a) and os.path.exists(b) and os.path.samefile(a, b):
            return True
    except OSError:
        pass
    return _resolved(a) == _resolved(b)


def export_target_conflict(db_path: Path, output: Path) -> str | None:
    """Describe why *output* must not be written, or None when it is safe."""
    db_path = Path(db_path)
    candidates: list[tuple[Path, str]] = [(db_path, "the ledger database")]
    real_db = Path(os.path.realpath(os.path.abspath(str(db_path))))
    bases = [db_path] if _resolved(db_path) == _resolved(real_db) and str(db_path) == str(real_db) else [db_path, real_db]
    for base in bases:
        for suffix in SIDECAR_SUFFIXES:
            candidates.append((Path(str(base) + suffix), f"the ledger database's SQLite {suffix[1:].upper()} file"))
    for candidate, what in candidates:
        if _same_file(output, candidate):
            return f"refusing to write export to {output}: it is {what} ({candidate}); choose a different --output path"
    return None


def cmd_export(conn, args, out, now: datetime, db_path: Path | None = None) -> int:
    from quotamorrow import exporter

    if args.output and db_path is not None:
        problem = export_target_conflict(Path(db_path), Path(args.output).expanduser())
        if problem:
            raise ValidationError(problem)
    if args.output:
        # Files are always written as UTF-8, independent of the terminal encoding.
        text = exporter.render(export_payload(conn, now), args.format)
        path = Path(args.output).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"Wrote {args.format} export to {path}", file=out)
    else:
        text = exporter.render(export_payload(conn, now), args.format, stream=out)
        out.write(text if text.endswith("\n") else text + "\n")
    return EXIT_OK

def _make_streams_encoding_safe() -> None:
    """Never crash with UnicodeEncodeError on legacy encodings such as cp1252.

    Characters the output encoding cannot represent are escaped (\\uXXXX)
    instead of raising. UTF-8 output is left unchanged.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
        if reconfigure is None or encoding in ("utf8", "utf8sig"):
            continue
        try:
            reconfigure(errors="backslashreplace")
        except (ValueError, OSError):  # pragma: no cover - detached or exotic streams
            pass


def main(argv: Sequence[str] | None = None, *, stdout=None, stderr=None, stdin=None) -> int:
    out = stdout or sys.stdout
    err = stderr or sys.stderr
    if stdout is None or stderr is None:
        _make_streams_encoding_safe()
    inp = stdin or sys.stdin
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help(out)
        return EXIT_OK

    conn = None
    try:
        now = parse_now(args.now)
        if args.command == "demo":
            from quotamorrow.demo import run_demo

            return run_demo(args.now, out, err)
        path = db.resolve_db_path(args.db)
        conn = db.connect(path)
        if args.command == "add":
            return cmd_add(conn, args, out)
        if args.command == "list":
            return cmd_list(conn, args, out)
        if args.command == "show":
            return cmd_show(conn, args, out)
        if args.command == "edit":
            return cmd_edit(conn, args, out)
        if args.command == "remove":
            return cmd_remove(conn, args, out, inp)
        if args.command == "status":
            return cmd_status(conn, args, out, now)
        if args.command == "upcoming":
            return cmd_upcoming(conn, args, out, now)
        if args.command == "usage":
            if args.usage_command == "add":
                return cmd_usage_add(conn, args, out, now)
            if args.usage_command == "list":
                return cmd_usage_list(conn, args, out)
            if args.usage_command == "import":
                return cmd_usage_import(conn, args, out)
            raise ValidationError("usage needs a subcommand: add, list or import")
        if args.command == "budget":
            if args.budget_command == "set":
                return cmd_budget_set(conn, args, out)
            if args.budget_command == "list":
                return cmd_budget_list(conn, args, out, now)
            if args.budget_command == "remove":
                return cmd_budget_remove(conn, args, out)
            raise ValidationError("budget needs a subcommand: set, list or remove")
        if args.command == "check":
            return cmd_check(conn, args, out, now)
        if args.command == "export":
            return cmd_export(conn, args, out, now, path)
        parser.error(f"unknown command {args.command}")  # pragma: no cover
    except (ValidationError, db.LedgerError) as exc:
        print(f"error: {exc}", file=err)
        return EXIT_ERROR
    except sqlite3.DatabaseError as exc:
        print(f"error: cannot use ledger database: {exc}", file=err)
        return EXIT_ERROR
    except OSError as exc:
        print(f"error: {exc}", file=err)
        return EXIT_ERROR
    finally:
        if conn is not None:
            conn.close()
    return EXIT_USAGE  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
