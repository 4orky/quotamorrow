"""Command-line interface for QuotaMorrow."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime, timezone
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
        description="QuotaMorrow (额度明日账本): local-first ledger for AI API subscriptions, "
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
        print(fmt.dumps([fmt.item_to_dict(i) for i in items]), file=out)
    else:
        print(fmt.render_list(items), file=out)
    return EXIT_OK


def cmd_show(conn: sqlite3.Connection, args: argparse.Namespace, out) -> int:
    item = db.get_item(conn, args.id)
    print(fmt.dumps(fmt.item_to_dict(item)) if args.json else fmt.render_show(item), file=out)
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
    entries = fmt.build_status(db.list_items(conn, args.type), now)
    if args.json:
        print(fmt.dumps({"generated_at": now.isoformat(timespec="seconds"), "items": entries}), file=out)
    else:
        print(fmt.render_status(entries, now.astimezone()), file=out)
    return EXIT_OK


def cmd_upcoming(conn: sqlite3.Connection, args: argparse.Namespace, out, now: datetime) -> int:
    if args.days < 0:
        raise ValidationError("--days must be 0 or greater")
    entries = fmt.build_upcoming(db.list_items(conn, args.type), now, args.days)
    if args.json:
        print(fmt.dumps({"generated_at": now.isoformat(timespec="seconds"), "days": args.days, "events": entries}), file=out)
    else:
        print(fmt.render_upcoming(entries, now.astimezone(), args.days), file=out)
    return EXIT_OK


def main(argv: Sequence[str] | None = None, *, stdout=None, stderr=None, stdin=None) -> int:
    out = stdout or sys.stdout
    err = stderr or sys.stderr
    inp = stdin or sys.stdin
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help(out)
        return EXIT_OK

    conn = None
    try:
        now = parse_now(args.now)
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
