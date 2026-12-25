"""SQLite storage for the QuotaMorrow ledger, with schema versioning."""

from __future__ import annotations

import os
import sqlite3
import uuid
import sys
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from quotamorrow.models import Budget, Item, UsageRecord, ValidationError, validate_budget, validate_usage, iso_utc, normalize_type, parse_utc, validate_item

SCHEMA_VERSION = 2

_MIGRATION_1 = """
CREATE TABLE IF NOT EXISTS items (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    type           TEXT    NOT NULL CHECK (type IN ('subscription', 'credit', 'free_quota', 'api_key')),
    provider       TEXT    NOT NULL,
    name           TEXT    NOT NULL,
    timezone       TEXT    NOT NULL DEFAULT 'UTC',
    notes          TEXT,
    price          TEXT,
    currency       TEXT,
    auto_renew     INTEGER CHECK (auto_renew IN (0, 1)),
    next_due       TEXT,
    amount         TEXT,
    unit           TEXT,
    limit_amount   TEXT,
    expires_at     TEXT,
    cycle_kind     TEXT CHECK (cycle_kind IN ('daily', 'weekly', 'monthly', 'interval', 'rolling')),
    cycle_at       TEXT,
    cycle_weekday  INTEGER CHECK (cycle_weekday BETWEEN 0 AND 6),
    cycle_day      INTEGER CHECK (cycle_day BETWEEN 1 AND 31),
    cycle_every_s  INTEGER CHECK (cycle_every_s > 0),
    cycle_anchor   TEXT,
    cycle_window_s INTEGER CHECK (cycle_window_s > 0),
    created_at     TEXT    NOT NULL,
    updated_at     TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_items_type ON items (type);
"""

_MIGRATION_2 = """
CREATE TABLE IF NOT EXISTS usage_records (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id      INTEGER NOT NULL REFERENCES items (id) ON DELETE CASCADE,
    amount       TEXT    NOT NULL,
    unit         TEXT,
    cost         TEXT,
    currency     TEXT,
    occurred_at  TEXT    NOT NULL,
    source       TEXT    NOT NULL CHECK (source IN ('manual', 'import', 'estimated')),
    notes        TEXT,
    external_id  TEXT,
    dedupe_key   TEXT    NOT NULL UNIQUE,
    created_at   TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_usage_item_time ON usage_records (item_id, occurred_at);

CREATE TABLE IF NOT EXISTS budgets (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    scope         TEXT    NOT NULL CHECK (scope IN ('overall', 'item')),
    item_id       INTEGER REFERENCES items (id) ON DELETE CASCADE,
    currency      TEXT    NOT NULL,
    amount        TEXT    NOT NULL,
    warn_pct      TEXT    NOT NULL DEFAULT '80',
    critical_pct  TEXT    NOT NULL DEFAULT '100',
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL,
    CHECK ((scope = 'overall' AND item_id IS NULL) OR (scope = 'item' AND item_id IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_budgets_overall ON budgets (currency) WHERE scope = 'overall';
CREATE UNIQUE INDEX IF NOT EXISTS idx_budgets_item ON budgets (item_id) WHERE scope = 'item';
"""

MIGRATIONS: dict[int, str] = {1: _MIGRATION_1, 2: _MIGRATION_2}

_COLUMNS = (
    "type", "provider", "name", "timezone", "notes", "price", "currency", "auto_renew",
    "next_due", "amount", "unit", "limit_amount", "expires_at", "cycle_kind", "cycle_at",
    "cycle_weekday", "cycle_day", "cycle_every_s", "cycle_anchor", "cycle_window_s",
    "created_at", "updated_at",
)


class LedgerError(Exception):
    """Storage-level error (missing item, unsupported schema, ...)."""


class ItemNotFound(LedgerError):
    pass


def default_db_path(
    platform: str | None = None,
    environ: dict[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    r"""Platform-appropriate default ledger path.

    `QUOTAMORROW_DB` overrides everything. Otherwise:
    Linux/BSD `${XDG_DATA_HOME:-~/.local/share}/quotamorrow/ledger.db`,
    macOS `~/Library/Application Support/quotamorrow/ledger.db`,
    Windows `%LOCALAPPDATA%\quotamorrow\ledger.db`.
    """
    env = os.environ if environ is None else environ
    override = env.get("QUOTAMORROW_DB", "").strip()
    if override:
        return Path(override).expanduser()
    plat = sys.platform if platform is None else platform
    base_home = Path.home() if home is None else home
    if plat == "win32":
        local = env.get("LOCALAPPDATA", "").strip()
        base = Path(local) if local else base_home / "AppData" / "Local"
    elif plat == "darwin":
        base = base_home / "Library" / "Application Support"
    else:
        xdg = env.get("XDG_DATA_HOME", "").strip()
        base = Path(xdg) if xdg and Path(xdg).is_absolute() else base_home / ".local" / "share"
    return base / "quotamorrow" / "ledger.db"


def resolve_db_path(cli_value: str | None) -> Path:
    if cli_value:
        return Path(cli_value).expanduser()
    return default_db_path()


def schema_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations in order; return the resulting schema version."""
    current = schema_version(conn)
    if current > SCHEMA_VERSION:
        raise LedgerError(
            f"ledger schema version {current} is newer than this QuotaMorrow supports "
            f"({SCHEMA_VERSION}); upgrade QuotaMorrow"
        )
    for version in sorted(MIGRATIONS):
        if version > current:
            conn.executescript("BEGIN;\n" + MIGRATIONS[version] + f"\nPRAGMA user_version = {version};\nCOMMIT;")
            current = version
    return current


def connect(path: Path | str) -> sqlite3.Connection:
    p = Path(path)
    if str(p) != ":memory:":
        p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        migrate(conn)
    except Exception:
        conn.close()
        raise
    return conn


# --------------------------------------------------------------------------
# Row conversion
# --------------------------------------------------------------------------


def _dec(text: str | None) -> Decimal | None:
    return None if text is None else Decimal(text)


def _row_to_item(row: sqlite3.Row) -> Item:
    cycle_at = None
    if row["cycle_at"]:
        hh, mm = row["cycle_at"].split(":")
        cycle_at = time(int(hh), int(mm))
    return Item(
        id=row["id"],
        type=row["type"],
        provider=row["provider"],
        name=row["name"],
        timezone=row["timezone"],
        notes=row["notes"],
        price=_dec(row["price"]),
        currency=row["currency"],
        auto_renew=None if row["auto_renew"] is None else bool(row["auto_renew"]),
        next_due=parse_utc(row["next_due"]),
        amount=_dec(row["amount"]),
        unit=row["unit"],
        limit_amount=_dec(row["limit_amount"]),
        expires_at=parse_utc(row["expires_at"]),
        cycle_kind=row["cycle_kind"],
        cycle_at=cycle_at,
        cycle_weekday=row["cycle_weekday"],
        cycle_day=row["cycle_day"],
        cycle_every=None if row["cycle_every_s"] is None else timedelta(seconds=row["cycle_every_s"]),
        cycle_anchor=parse_utc(row["cycle_anchor"]),
        cycle_window=None if row["cycle_window_s"] is None else timedelta(seconds=row["cycle_window_s"]),
        created_at=parse_utc(row["created_at"]),
        updated_at=parse_utc(row["updated_at"]),
    )


def _item_values(item: Item) -> dict[str, object]:
    return {
        "type": item.type,
        "provider": item.provider,
        "name": item.name,
        "timezone": item.timezone,
        "notes": item.notes,
        "price": None if item.price is None else str(item.price),
        "currency": item.currency,
        "auto_renew": None if item.auto_renew is None else int(item.auto_renew),
        "next_due": iso_utc(item.next_due),
        "amount": None if item.amount is None else str(item.amount),
        "unit": item.unit,
        "limit_amount": None if item.limit_amount is None else str(item.limit_amount),
        "expires_at": iso_utc(item.expires_at),
        "cycle_kind": item.cycle_kind,
        "cycle_at": None if item.cycle_at is None else item.cycle_at.strftime("%H:%M"),
        "cycle_weekday": item.cycle_weekday,
        "cycle_day": item.cycle_day,
        "cycle_every_s": None if item.cycle_every is None else int(item.cycle_every.total_seconds()),
        "cycle_anchor": iso_utc(item.cycle_anchor),
        "cycle_window_s": None if item.cycle_window is None else int(item.cycle_window.total_seconds()),
        "created_at": iso_utc(item.created_at),
        "updated_at": iso_utc(item.updated_at),
    }


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


# --------------------------------------------------------------------------
# CRUD
# --------------------------------------------------------------------------


def add_item(conn: sqlite3.Connection, item: Item) -> Item:
    validate_item(item)
    stamp = _now()
    item.created_at = stamp
    item.updated_at = stamp
    values = _item_values(item)
    cols = ", ".join(_COLUMNS)
    marks = ", ".join(f":{c}" for c in _COLUMNS)
    with conn:
        cur = conn.execute(f"INSERT INTO items ({cols}) VALUES ({marks})", values)
    item.id = int(cur.lastrowid)
    return get_item(conn, item.id)


def get_item(conn: sqlite3.Connection, item_id: int) -> Item:
    row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        raise ItemNotFound(f"no item with id {item_id}")
    return _row_to_item(row)


def list_items(conn: sqlite3.Connection, item_type: str | None = None) -> list[Item]:
    if item_type is None:
        rows = conn.execute("SELECT * FROM items ORDER BY id").fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM items WHERE type = ? ORDER BY id", (normalize_type(item_type),)
        ).fetchall()
    return [_row_to_item(r) for r in rows]


def update_item(conn: sqlite3.Connection, item: Item) -> Item:
    if item.id is None:
        raise LedgerError("cannot update an item without an id")
    get_item(conn, item.id)  # raises if missing
    validate_item(item)
    item.updated_at = _now()
    values = _item_values(item)
    assignments = ", ".join(f"{c} = :{c}" for c in _COLUMNS if c != "created_at")
    values["id"] = item.id
    with conn:
        conn.execute(f"UPDATE items SET {assignments} WHERE id = :id", values)
    return get_item(conn, item.id)


def delete_item(conn: sqlite3.Connection, item_id: int) -> Item:
    item = get_item(conn, item_id)
    with conn:
        conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
    return item


# --------------------------------------------------------------------------
# Usage records
# --------------------------------------------------------------------------


def _row_to_usage(row: sqlite3.Row) -> UsageRecord:
    return UsageRecord(
        id=row["id"],
        item_id=row["item_id"],
        amount=Decimal(row["amount"]),
        unit=row["unit"],
        cost=_dec(row["cost"]),
        currency=row["currency"],
        occurred_at=parse_utc(row["occurred_at"]),  # type: ignore[arg-type]
        source=row["source"],
        notes=row["notes"],
        external_id=row["external_id"],
        dedupe_key=row["dedupe_key"],
        created_at=parse_utc(row["created_at"]),
    )


def usage_exists(conn: sqlite3.Connection, dedupe_key: str) -> bool:
    row = conn.execute("SELECT 1 FROM usage_records WHERE dedupe_key = ?", (dedupe_key,)).fetchone()
    return row is not None


def insert_usage(conn: sqlite3.Connection, record: UsageRecord, *, commit: bool = True) -> UsageRecord | None:
    """Insert a validated usage record.

    Returns the stored record, or None when a record with the same dedupe key
    already exists (the insert is then skipped, which makes imports idempotent).
    """
    validate_usage(record)
    get_item(conn, record.item_id)
    if not record.dedupe_key:
        record.dedupe_key = "manual:" + uuid.uuid4().hex
    record.created_at = _now()
    sql = (
        "INSERT OR IGNORE INTO usage_records "
        "(item_id, amount, unit, cost, currency, occurred_at, source, notes, external_id, dedupe_key, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
    )
    params = (
        record.item_id,
        str(record.amount),
        record.unit,
        None if record.cost is None else str(record.cost),
        record.currency,
        iso_utc(record.occurred_at),
        record.source,
        record.notes,
        record.external_id,
        record.dedupe_key,
        iso_utc(record.created_at),
    )
    if commit:
        with conn:
            cur = conn.execute(sql, params)
    else:
        cur = conn.execute(sql, params)
    if cur.rowcount == 0:
        return None
    row = conn.execute("SELECT * FROM usage_records WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _row_to_usage(row)


def list_usage(
    conn: sqlite3.Connection,
    item_id: int | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> list[UsageRecord]:
    """Usage records ordered by time. *since* is inclusive, *until* is exclusive."""
    clauses: list[str] = []
    params: list[object] = []
    if item_id is not None:
        clauses.append("item_id = ?")
        params.append(item_id)
    if since is not None:
        clauses.append("occurred_at >= ?")
        params.append(iso_utc(since))
    if until is not None:
        clauses.append("occurred_at < ?")
        params.append(iso_utc(until))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM usage_records{where} ORDER BY occurred_at, id", params
    ).fetchall()
    return [_row_to_usage(r) for r in rows]


def delete_usage(conn: sqlite3.Connection, usage_id: int) -> UsageRecord:
    row = conn.execute("SELECT * FROM usage_records WHERE id = ?", (usage_id,)).fetchone()
    if row is None:
        raise LedgerError(f"no usage record with id {usage_id}")
    with conn:
        conn.execute("DELETE FROM usage_records WHERE id = ?", (usage_id,))
    return _row_to_usage(row)


# --------------------------------------------------------------------------
# Budgets
# --------------------------------------------------------------------------


def _row_to_budget(row: sqlite3.Row) -> Budget:
    return Budget(
        id=row["id"],
        scope=row["scope"],
        item_id=row["item_id"],
        currency=row["currency"],
        amount=Decimal(row["amount"]),
        warn_pct=Decimal(row["warn_pct"]),
        critical_pct=Decimal(row["critical_pct"]),
        created_at=parse_utc(row["created_at"]),
        updated_at=parse_utc(row["updated_at"]),
    )


def set_budget(conn: sqlite3.Connection, budget: Budget) -> tuple[Budget, bool]:
    """Create or replace a budget. Returns (budget, created)."""
    validate_budget(budget)
    if budget.item_id is not None:
        get_item(conn, budget.item_id)
    if budget.scope == "overall":
        existing = conn.execute(
            "SELECT * FROM budgets WHERE scope = 'overall' AND currency = ?", (budget.currency,)
        ).fetchone()
    else:
        existing = conn.execute(
            "SELECT * FROM budgets WHERE scope = 'item' AND item_id = ?", (budget.item_id,)
        ).fetchone()
    stamp = iso_utc(_now())
    with conn:
        if existing is None:
            cur = conn.execute(
                "INSERT INTO budgets (scope, item_id, currency, amount, warn_pct, critical_pct, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (budget.scope, budget.item_id, budget.currency, str(budget.amount),
                 str(budget.warn_pct), str(budget.critical_pct), stamp, stamp),
            )
            budget_id = int(cur.lastrowid)
        else:
            budget_id = int(existing["id"])
            conn.execute(
                "UPDATE budgets SET currency = ?, amount = ?, warn_pct = ?, critical_pct = ?, updated_at = ? WHERE id = ?",
                (budget.currency, str(budget.amount), str(budget.warn_pct), str(budget.critical_pct), stamp, budget_id),
            )
    row = conn.execute("SELECT * FROM budgets WHERE id = ?", (budget_id,)).fetchone()
    return _row_to_budget(row), existing is None


def list_budgets(conn: sqlite3.Connection) -> list[Budget]:
    rows = conn.execute(
        "SELECT * FROM budgets ORDER BY CASE scope WHEN 'overall' THEN 0 ELSE 1 END, item_id, currency"
    ).fetchall()
    return [_row_to_budget(r) for r in rows]


def get_budget(conn: sqlite3.Connection, budget_id: int) -> Budget:
    row = conn.execute("SELECT * FROM budgets WHERE id = ?", (budget_id,)).fetchone()
    if row is None:
        raise LedgerError(f"no budget with id {budget_id}")
    return _row_to_budget(row)


def delete_budget(conn: sqlite3.Connection, budget_id: int) -> Budget:
    budget = get_budget(conn, budget_id)
    with conn:
        conn.execute("DELETE FROM budgets WHERE id = ?", (budget_id,))
    return budget


__all__ = [
    "SCHEMA_VERSION", "LedgerError", "ItemNotFound", "ValidationError",
    "default_db_path", "resolve_db_path", "connect", "migrate", "schema_version",
    "add_item", "get_item", "list_items", "update_item", "delete_item",
    "usage_exists", "insert_usage", "list_usage", "delete_usage",
    "set_budget", "list_budgets", "get_budget", "delete_budget",
]
