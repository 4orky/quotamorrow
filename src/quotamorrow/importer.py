"""Usage import from CSV and JSON files, with field mapping and deduplication.

The importer never talks to the network: it only reads a local file.

Deduplication
-------------
Every imported row gets a deterministic `dedupe_key` stored under a UNIQUE
constraint:

* If the row has an external id (column `id` / `external_id` by default),
  the key is `import:id:<item_id>:<external_id>`.
* Otherwise the key is `import:row:<sha256>:<n>` where the hash covers the
  item, timestamp (UTC), amount, unit, cost, currency and notes, and `n` is
  the index of this row among identical rows *in the same file*. Identical
  rows inside one file are therefore kept, while importing the same file again
  produces the same keys and inserts nothing.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from quotamorrow.models import (
    Item,
    UsageRecord,
    ValidationError,
    decimal_text,
    iso_utc,
    parse_user_datetime,
    validate_usage,
)

FIELDS = ("item", "amount", "unit", "cost", "currency", "at", "source", "notes", "id")

ALIASES: dict[str, tuple[str, ...]] = {
    "item": ("item", "item_id", "itemid"),
    "amount": ("amount", "usage", "quantity", "qty"),
    "unit": ("unit", "units"),
    "cost": ("cost", "spend"),
    "currency": ("currency", "ccy"),
    "at": ("at", "timestamp", "time", "date", "occurred_at", "datetime"),
    "source": ("source",),
    "notes": ("notes", "note", "description"),
    "id": ("id", "external_id", "record_id", "request_id"),
}


@dataclass
class ImportRow:
    line: int
    record: UsageRecord
    duplicate: bool = False
    conflict: bool = False


@dataclass
class ImportPlan:
    path: str
    fmt: str
    rows: list[ImportRow] = field(default_factory=list)
    mapping: dict[str, str] = field(default_factory=dict)
    conflicts: list[str] = field(default_factory=list)

    @property
    def to_insert(self) -> list[ImportRow]:
        return [r for r in self.rows if not r.duplicate and not r.conflict]

    @property
    def duplicates(self) -> list[ImportRow]:
        return [r for r in self.rows if r.duplicate]


def parse_map(specs: list[str] | None) -> dict[str, str]:
    """Parse `--map field=column` options into {field: column}."""
    mapping: dict[str, str] = {}
    for spec in specs or []:
        if "=" not in spec:
            raise ValidationError(f"invalid --map {spec!r}; use FIELD=COLUMN")
        target, column = spec.split("=", 1)
        target = target.strip().lower().replace("-", "_")
        if target in ("timestamp", "time", "date", "occurred_at"):
            target = "at"
        if target in ("external_id", "record_id"):
            target = "id"
        if target == "item_id":
            target = "item"
        if target not in FIELDS:
            raise ValidationError(f"unknown --map field {target!r}; choose from {', '.join(FIELDS)}")
        column = column.strip()
        if not column:
            raise ValidationError(f"--map {spec!r} has an empty column name")
        mapping[target] = column
    return mapping


def detect_format(path: Path, explicit: str | None) -> str:
    if explicit and explicit != "auto":
        return explicit
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return "csv"
    if suffix == ".json":
        return "json"
    raise ValidationError(f"cannot detect format of {path.name!r}; use --format csv or --format json")


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationError(f"{path.name} is not valid UTF-8 text") from exc


def read_rows(path: Path, fmt: str) -> list[tuple[int, dict[str, Any]]]:
    text = _read_text(path)
    if fmt == "csv":
        reader = csv.DictReader(io.StringIO(text))
        if reader.fieldnames is None:
            raise ValidationError(f"{path.name} is empty")
        rows = []
        for raw in reader:
            if all((v is None or str(v).strip() == "") for v in raw.values()):
                continue
            rows.append((reader.line_num, {k: v for k, v in raw.items() if k is not None}))
        return rows
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"{path.name} is not valid JSON: {exc.msg} (line {exc.lineno})") from exc
    if isinstance(data, dict):
        for key in ("records", "usage", "rows", "data"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
        else:
            raise ValidationError("JSON import must be a list of records or an object with a 'records' list")
    if not isinstance(data, list):
        raise ValidationError("JSON import must be a list of records")
    rows = []
    for index, entry in enumerate(data, start=1):
        if not isinstance(entry, dict):
            raise ValidationError(f"JSON record {index} is not an object")
        rows.append((index, entry))
    return rows


def resolve_columns(sample_keys: list[str], mapping: dict[str, str], allow_missing_item: bool = False) -> dict[str, str]:
    """Return {field: column} using explicit mapping first, then known aliases."""
    lower = {k.strip().lower(): k for k in sample_keys}
    resolved: dict[str, str] = {}
    for fname in FIELDS:
        if fname in mapping:
            wanted = mapping[fname]
            if wanted in sample_keys:
                resolved[fname] = wanted
            elif wanted.lower() in lower:
                resolved[fname] = lower[wanted.lower()]
            else:
                raise ValidationError(
                    f"column {wanted!r} (mapped to {fname}) not found; columns: {', '.join(sample_keys)}"
                )
            continue
        for alias in ALIASES[fname]:
            if alias in lower:
                resolved[fname] = lower[alias]
                break
    if "item" not in resolved and not allow_missing_item:
        raise ValidationError(
            f"no column for 'item'; columns: {', '.join(sample_keys)}. Map it with --map item=COLUMN or pass --item"
        )
    if "amount" not in resolved:
        raise ValidationError(
            f"no column for 'amount'; columns: {', '.join(sample_keys)}. Map it with --map amount=COLUMN"
        )
    return resolved


def _cell(row: dict[str, Any], column: str | None) -> str | None:
    if column is None or column not in row:
        return None
    value = row[column]
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text or None


def _decimal(text: str, what: str, line: int) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ValidationError(f"row {line}: {what} must be a number, got {text!r}") from exc
    if not value.is_finite() or value < 0:
        raise ValidationError(f"row {line}: {what} must be a non-negative finite number")
    return value


class ItemResolver:
    """Resolve an item reference: numeric id, unique name, or 'provider/name'."""

    def __init__(self, items: list[Item]):
        self.items = items
        self.by_id = {i.id: i for i in items}

    def resolve(self, ref: str, line: int) -> Item:
        text = ref.strip()
        if text.isdigit():
            item = self.by_id.get(int(text))
            if item is None:
                raise ValidationError(f"row {line}: no item with id {text}")
            return item
        if "/" in text:
            provider, name = (part.strip().lower() for part in text.split("/", 1))
            matches = [i for i in self.items if i.provider.lower() == provider and i.name.lower() == name]
        else:
            matches = [i for i in self.items if i.name.lower() == text.lower()]
        if not matches:
            raise ValidationError(f"row {line}: no item matches {ref!r}")
        if len(matches) > 1:
            ids = ", ".join(str(i.id) for i in matches)
            raise ValidationError(f"row {line}: {ref!r} matches several items (ids {ids}); use the id")
        return matches[0]


def same_usage_content(a: UsageRecord, b: UsageRecord) -> bool:
    """True when two usage records carry the same stored content.

    Compared fields: item, amount, unit (case-insensitive), timestamp (UTC),
    cost, currency and notes. `source` is metadata about how the row arrived
    and is not part of the comparison.
    """
    def unit(value: str | None) -> str:
        return (value or "").strip().lower()

    return (
        a.item_id == b.item_id
        and Decimal(a.amount) == Decimal(b.amount)
        and unit(a.unit) == unit(b.unit)
        and iso_utc(a.occurred_at) == iso_utc(b.occurred_at)
        and (None if a.cost is None else Decimal(a.cost)) == (None if b.cost is None else Decimal(b.cost))
        and (a.currency or None) == (b.currency or None)
        and (a.notes or None) == (b.notes or None)
    )


def _describe_difference(a: UsageRecord, b: UsageRecord) -> str:
    diffs = []
    if a.item_id != b.item_id:
        diffs.append(f"item {a.item_id} vs {b.item_id}")
    if Decimal(a.amount) != Decimal(b.amount):
        diffs.append(f"amount {decimal_text(a.amount)} vs {decimal_text(b.amount)}")
    if (a.unit or "").strip().lower() != (b.unit or "").strip().lower():
        diffs.append(f"unit {a.unit!r} vs {b.unit!r}")
    if iso_utc(a.occurred_at) != iso_utc(b.occurred_at):
        diffs.append(f"time {iso_utc(a.occurred_at)} vs {iso_utc(b.occurred_at)}")
    if (None if a.cost is None else Decimal(a.cost)) != (None if b.cost is None else Decimal(b.cost)):
        diffs.append(f"cost {decimal_text(a.cost)} vs {decimal_text(b.cost)}")
    if (a.currency or None) != (b.currency or None):
        diffs.append(f"currency {a.currency!r} vs {b.currency!r}")
    if (a.notes or None) != (b.notes or None):
        diffs.append(f"notes {a.notes!r} vs {b.notes!r}")
    return "; ".join(diffs) or "content differs"


def content_key(record: UsageRecord) -> str:
    parts = [
        str(record.item_id),
        iso_utc(record.occurred_at) or "",
        decimal_text(record.amount) or "",
        (record.unit or "").lower(),
        decimal_text(record.cost) or "",
        record.currency or "",
        record.notes or "",
    ]
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:32]


def build_plan(
    path: Path,
    items: list[Item],
    existing_keys: set[str],
    *,
    fmt: str | None = None,
    mapping: dict[str, str] | None = None,
    default_item: str | None = None,
    existing_records: dict[str, UsageRecord] | None = None,
) -> ImportPlan:
    fmt = detect_format(path, fmt)
    raw_rows = read_rows(path, fmt)
    plan = ImportPlan(path=str(path), fmt=fmt)
    if not raw_rows:
        return plan
    columns = resolve_columns(
        list(raw_rows[0][1].keys()), mapping or {}, allow_missing_item=bool(default_item)
    )
    plan.mapping = columns
    resolver = ItemResolver(items)
    seen: Counter[str] = Counter()
    seen_ids: dict[str, tuple[int, UsageRecord]] = {}
    for line, raw in raw_rows:
        item_ref = _cell(raw, columns.get("item")) or default_item
        if not item_ref:
            raise ValidationError(f"row {line}: missing item (add an item column or pass --item)")
        item = resolver.resolve(item_ref, line)
        assert item.id is not None
        amount_text = _cell(raw, columns.get("amount"))
        if amount_text is None:
            raise ValidationError(f"row {line}: missing amount")
        amount = _decimal(amount_text, "amount", line)
        cost_text = _cell(raw, columns.get("cost"))
        cost = _decimal(cost_text, "cost", line) if cost_text is not None else None
        at_text = _cell(raw, columns.get("at"))
        if at_text is None:
            raise ValidationError(
                f"row {line}: missing timestamp; imports need a stable time so re-imports can be deduplicated"
            )
        try:
            occurred = parse_user_datetime(at_text, item.timezone)
        except ValidationError as exc:
            raise ValidationError(f"row {line}: {exc}") from exc
        source = (_cell(raw, columns.get("source")) or "import").lower()
        record = UsageRecord(
            item_id=item.id,
            amount=amount,
            unit=_cell(raw, columns.get("unit")) or item.unit,
            cost=cost,
            currency=_cell(raw, columns.get("currency")),
            occurred_at=occurred,
            source=source,
            notes=_cell(raw, columns.get("notes")),
            external_id=_cell(raw, columns.get("id")),
        )
        try:
            validate_usage(record)
        except ValidationError as exc:
            raise ValidationError(f"row {line}: {exc}") from exc
        duplicate_in_file = False
        conflicted = False
        if record.external_id:
            key = f"import:id:{record.item_id}:{record.external_id}"
            first = seen_ids.get(key)
            if first is not None:
                first_line, first_record = first
                if same_usage_content(first_record, record):
                    duplicate_in_file = True
                else:
                    conflicted = True
                    plan.conflicts.append(
                        f"external id {record.external_id!r}: row {line} differs from row {first_line} "
                        f"in the same file ({_describe_difference(first_record, record)})"
                    )
            else:
                seen_ids[key] = (line, record)
            stored = (existing_records or {}).get(key)
            if stored is not None and not same_usage_content(stored, record):
                conflicted = True
                plan.conflicts.append(
                    f"external id {record.external_id!r}: row {line} differs from the record already in the ledger "
                    f"(usage #{stored.id}; stored vs file: {_describe_difference(stored, record)})"
                )
        else:
            base = content_key(record)
            n = seen[base]
            seen[base] += 1
            key = f"import:row:{base}:{n}"
        record.dedupe_key = key
        row = ImportRow(line, record, duplicate=duplicate_in_file or key in existing_keys)
        row.conflict = conflicted
        plan.rows.append(row)
    return plan
