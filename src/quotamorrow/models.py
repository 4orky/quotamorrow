"""Data model, input parsing and validation for QuotaMorrow ledger items."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, fields
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ITEM_TYPES = ("subscription", "credit", "free_quota", "api_key")
CYCLE_KINDS = ("daily", "weekly", "monthly", "interval", "rolling")

WEEKDAYS = {
    "mon": 0, "monday": 0,
    "tue": 1, "tuesday": 1,
    "wed": 2, "wednesday": 2,
    "thu": 3, "thursday": 3,
    "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}
WEEKDAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class ValidationError(ValueError):
    """Raised when user input is invalid. The message is safe to show."""


# --------------------------------------------------------------------------
# Secret guard
# --------------------------------------------------------------------------

# Well-known API key / token formats. This is a safety net against pasting a
# secret into a label or note by accident, not a complete secret scanner.
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("OpenAI/Anthropic-style key (sk-...)", re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{16,}")),
    ("Google API key (AIza...)", re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_\-]{20,}")),
    ("GitHub token (ghp_/gho_/ghu_/ghs_/ghr_...)", re.compile(r"(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{20,}")),
    ("GitHub fine-grained token (github_pat_...)", re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    ("xAI key (xai-...)", re.compile(r"(?<![A-Za-z0-9])xai-[A-Za-z0-9_\-]{16,}")),
    ("Slack token (xox...)", re.compile(r"(?<![A-Za-z0-9])xox[abprs]-[A-Za-z0-9\-]{10,}")),
    ("AWS access key id (AKIA...)", re.compile(r"(?<![A-Z0-9])AKIA[0-9A-Z]{16}(?![A-Z0-9])")),
    ("bearer token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{16,}")),
)


def find_secret(text: str | None) -> str | None:
    """Return a description of the first secret-looking pattern in *text*."""
    if not text:
        return None
    for label, pattern in _SECRET_PATTERNS:
        if pattern.search(text):
            return label
    return None


def guard_no_secrets(field_name: str, text: str | None) -> None:
    label = find_secret(text)
    if label:
        raise ValidationError(
            f"{field_name} looks like it contains a secret ({label}). "
            "QuotaMorrow never stores API keys or tokens; use a short label instead."
        )


# --------------------------------------------------------------------------
# Time zones and timestamps
# --------------------------------------------------------------------------


def validate_timezone(name: str) -> str:
    name = name.strip()
    if not name:
        raise ValidationError("timezone must not be empty")
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValidationError(f"unknown IANA timezone: {name!r}") from exc
    return name


def system_timezone_name() -> str:
    """Best-effort IANA name of the system time zone, falling back to UTC."""
    tz_env = os.environ.get("TZ", "").strip().lstrip(":")
    if tz_env:
        try:
            ZoneInfo(tz_env)
            return tz_env
        except (ZoneInfoNotFoundError, ValueError):
            pass
    try:
        link = Path("/etc/localtime")
        if link.is_symlink():
            target = os.readlink(link)
            marker = "zoneinfo/"
            if marker in target:
                candidate = target.split(marker, 1)[1]
                ZoneInfo(candidate)
                return candidate
    except (OSError, ZoneInfoNotFoundError, ValueError):
        pass
    return "UTC"


def to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("naive datetime where an aware datetime was required")
    return dt.astimezone(timezone.utc)


def iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return to_utc(dt).isoformat(timespec="seconds")


def parse_utc(text: str | None) -> datetime | None:
    if text is None:
        return None
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_user_datetime(text: str, tz_name: str, *, date_only_end_of_day: bool = False) -> datetime:
    """Parse a user timestamp.

    * `YYYY-MM-DD` is midnight in *tz_name*, or the last second of that day
      when *date_only_end_of_day* is true (used for expiry dates, so a credit
      "expires 2027-01-31" stays valid through that whole day).
    * `YYYY-MM-DDTHH:MM[:SS]` without an offset is wall-clock time in *tz_name*.
    * A timestamp with an explicit offset (or `Z`) is absolute.
    """
    raw = text.strip()
    if not raw:
        raise ValidationError("timestamp must not be empty")
    tz = ZoneInfo(tz_name)
    if _DATE_ONLY.match(raw):
        try:
            d = date.fromisoformat(raw)
        except ValueError as exc:
            raise ValidationError(f"invalid date: {text!r}") from exc
        t = time(23, 59, 59) if date_only_end_of_day else time(0, 0)
        return datetime.combine(d, t, tzinfo=tz)
    iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError as exc:
        raise ValidationError(
            f"invalid timestamp {text!r}; use YYYY-MM-DD, YYYY-MM-DDTHH:MM "
            "or an ISO 8601 timestamp with offset"
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt


def parse_hhmm(text: str) -> time:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", text.strip())
    if not m:
        raise ValidationError(f"invalid time of day {text!r}; use HH:MM")
    hour, minute = int(m.group(1)), int(m.group(2))
    if hour > 23 or minute > 59:
        raise ValidationError(f"invalid time of day {text!r}; use HH:MM")
    return time(hour, minute)


_DURATION = re.compile(r"^(\d+)\s*([mhdw])$", re.IGNORECASE)
_UNIT_SECONDS = {"m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}


def parse_duration(text: str, *, allowed_units: str = "mhdw") -> timedelta:
    m = _DURATION.match(text.strip())
    if not m or m.group(2).lower() not in allowed_units:
        examples = ", ".join(
            f"{n}{u}" for u, n in (("m", 30), ("h", 5), ("d", 7), ("w", 1)) if u in allowed_units
        )
        raise ValidationError(f"invalid duration {text!r}; examples: {examples}")
    value = int(m.group(1))
    if value <= 0:
        raise ValidationError("duration must be greater than zero")
    return timedelta(seconds=value * _UNIT_SECONDS[m.group(2).lower()])


def format_duration(delta: timedelta) -> str:
    seconds = int(delta.total_seconds())
    for unit, size in (("w", 604800), ("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size and seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def parse_weekday(text: str) -> int:
    key = text.strip().lower()
    if key in WEEKDAYS:
        return WEEKDAYS[key]
    raise ValidationError(f"invalid weekday {text!r}; use mon, tue, wed, thu, fri, sat or sun")


def parse_decimal(text: str, field_name: str) -> Decimal:
    try:
        value = Decimal(text.strip())
    except (InvalidOperation, AttributeError) as exc:
        raise ValidationError(f"{field_name} must be a number, got {text!r}") from exc
    if not value.is_finite():
        raise ValidationError(f"{field_name} must be a finite number")
    if value < 0:
        raise ValidationError(f"{field_name} must not be negative")
    return value


def decimal_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def parse_bool(text: str) -> bool:
    key = text.strip().lower()
    if key in ("yes", "y", "true", "1", "on"):
        return True
    if key in ("no", "n", "false", "0", "off"):
        return False
    raise ValidationError(f"expected yes or no, got {text!r}")


def clean_text(value: str | None, field_name: str, *, required: bool) -> str | None:
    if value is None:
        if required:
            raise ValidationError(f"{field_name} is required")
        return None
    value = value.strip()
    if not value:
        if required:
            raise ValidationError(f"{field_name} must not be empty")
        return None
    if len(value) > 500:
        raise ValidationError(f"{field_name} is too long (max 500 characters)")
    guard_no_secrets(field_name, value)
    return value


# --------------------------------------------------------------------------
# Items
# --------------------------------------------------------------------------


@dataclass
class Item:
    """One ledger entry. Type-specific fields are `None` when not applicable."""

    type: str
    provider: str
    name: str
    timezone: str = "UTC"
    notes: str | None = None
    # subscription
    price: Decimal | None = None
    currency: str | None = None
    auto_renew: bool | None = None
    next_due: datetime | None = None  # aware; renewal / end anchor
    # credit
    amount: Decimal | None = None
    unit: str | None = None  # credit unit or free_quota unit
    # free_quota
    limit_amount: Decimal | None = None
    # credit / api_key
    expires_at: datetime | None = None  # aware
    # subscription billing cycle / free_quota reset rule
    cycle_kind: str | None = None
    cycle_at: time | None = None
    cycle_weekday: int | None = None
    cycle_day: int | None = None
    cycle_every: timedelta | None = None
    cycle_anchor: datetime | None = None  # aware, interval
    cycle_window: timedelta | None = None  # rolling
    # bookkeeping
    id: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def copy(self) -> "Item":
        clone = Item(type=self.type, provider=self.provider, name=self.name)
        for f in fields(self):
            setattr(clone, f.name, getattr(self, f.name))
        return clone


COMMON_FIELDS = {"provider", "name", "timezone", "notes"}
TYPE_FIELDS: dict[str, set[str]] = {
    "subscription": {"price", "currency", "auto_renew", "next_due", "cycle"},
    "credit": {"amount", "unit", "expires_at"},
    "free_quota": {"limit_amount", "unit", "cycle"},
    "api_key": {"expires_at"},
}
CYCLE_FIELDS = {
    "cycle_kind", "cycle_at", "cycle_weekday", "cycle_day",
    "cycle_every", "cycle_anchor", "cycle_window",
}
BOOKKEEPING_FIELDS = {"id", "type", "created_at", "updated_at"}


def normalize_type(text: str) -> str:
    key = text.strip().lower().replace("-", "_")
    aliases = {"freequota": "free_quota", "apikey": "api_key", "key": "api_key", "sub": "subscription"}
    key = aliases.get(key, key)
    if key not in ITEM_TYPES:
        raise ValidationError(f"unknown item type {text!r}; choose from {', '.join(ITEM_TYPES)}")
    return key


def validate_cycle(item: Item) -> None:
    kind = item.cycle_kind
    if kind is None:
        for name in CYCLE_FIELDS - {"cycle_kind"}:
            if getattr(item, name) is not None:
                raise ValidationError(f"--{name[6:].replace('_', '-')} needs --cycle")
        return
    kind = kind.strip().lower()
    item.cycle_kind = kind
    if kind not in CYCLE_KINDS:
        raise ValidationError(f"unknown cycle {kind!r}; choose from {', '.join(CYCLE_KINDS)}")
    if kind in ("daily", "weekly", "monthly") and item.cycle_at is None:
        item.cycle_at = time(0, 0)
    if kind == "weekly" and item.cycle_weekday is None:
        raise ValidationError("weekly cycle needs --weekday (mon..sun)")
    if kind == "monthly":
        if item.cycle_day is None:
            if item.next_due is not None:
                item.cycle_day = item.next_due.astimezone(ZoneInfo(item.timezone)).day
            else:
                raise ValidationError("monthly cycle needs --day (1-31)")
        if not 1 <= item.cycle_day <= 31:
            raise ValidationError("monthly --day must be between 1 and 31")
    if kind == "interval":
        if item.cycle_every is None:
            raise ValidationError("interval cycle needs --every (e.g. 12h, 3d)")
        if item.cycle_anchor is None:
            if item.next_due is not None:
                item.cycle_anchor = item.next_due
            else:
                raise ValidationError("interval cycle needs --anchor (a timestamp)")
    if kind == "rolling" and item.cycle_window is None:
        raise ValidationError("rolling cycle needs --window (e.g. 5h, 7d)")

    foreign = {
        "daily": ("cycle_weekday", "cycle_day", "cycle_every", "cycle_anchor", "cycle_window"),
        "weekly": ("cycle_day", "cycle_every", "cycle_anchor", "cycle_window"),
        "monthly": ("cycle_weekday", "cycle_every", "cycle_anchor", "cycle_window"),
        "interval": ("cycle_at", "cycle_weekday", "cycle_day", "cycle_window"),
        "rolling": ("cycle_at", "cycle_weekday", "cycle_day", "cycle_every", "cycle_anchor"),
    }[kind]
    flag_names = {
        "cycle_at": "--at", "cycle_weekday": "--weekday", "cycle_day": "--day",
        "cycle_every": "--every", "cycle_anchor": "--anchor", "cycle_window": "--window",
    }
    for name in foreign:
        if getattr(item, name) is not None:
            raise ValidationError(f"{flag_names[name]} does not apply to a {kind} cycle")


def validate_item(item: Item) -> Item:
    """Validate and normalise *item* in place; return it."""
    item.type = normalize_type(item.type)
    item.provider = clean_text(item.provider, "provider", required=True)  # type: ignore[assignment]
    item.name = clean_text(item.name, "name", required=True)  # type: ignore[assignment]
    item.notes = clean_text(item.notes, "notes", required=False)
    item.timezone = validate_timezone(item.timezone or "UTC")
    if item.currency is not None:
        item.currency = item.currency.strip().upper() or None
        if item.currency and not re.fullmatch(r"[A-Z]{3}", item.currency):
            raise ValidationError(f"currency must be a 3-letter code, got {item.currency!r}")
    if item.unit is not None:
        item.unit = clean_text(item.unit, "unit", required=False)

    allowed = set(COMMON_FIELDS) | TYPE_FIELDS[item.type]
    if "cycle" in allowed:
        allowed |= CYCLE_FIELDS
    for f in fields(item):
        if f.name in BOOKKEEPING_FIELDS or f.name in allowed:
            continue
        if getattr(item, f.name) is not None:
            flag = f.name.replace("limit_amount", "limit").replace("expires_at", "expires")
            raise ValidationError(f"--{flag.replace('_', '-')} does not apply to {item.type}")

    if item.type == "subscription":
        if item.auto_renew is None:
            item.auto_renew = True
        if item.cycle_kind is None and item.next_due is None:
            raise ValidationError("subscription needs a billing cycle (--cycle ...) or --next-due")
    elif item.type == "credit":
        if item.amount is None:
            raise ValidationError("credit needs --amount")
    elif item.type == "free_quota":
        if item.limit_amount is None:
            raise ValidationError("free_quota needs --limit")
        if item.cycle_kind is None:
            raise ValidationError("free_quota needs a reset rule (--cycle ...)")
    elif item.type == "api_key":
        if item.expires_at is None:
            raise ValidationError("api_key needs --expires (the expiry date of the key)")

    validate_cycle(item)
    return item


# --------------------------------------------------------------------------
# Usage records and budgets
# --------------------------------------------------------------------------

USAGE_SOURCES = ("manual", "import", "estimated")


@dataclass
class UsageRecord:
    """One recorded use of an item (quota units consumed and/or money spent)."""

    item_id: int
    amount: Decimal
    occurred_at: datetime  # aware
    unit: str | None = None
    cost: Decimal | None = None
    currency: str | None = None
    source: str = "manual"
    notes: str | None = None
    external_id: str | None = None
    dedupe_key: str | None = None
    id: int | None = None
    created_at: datetime | None = None


@dataclass
class Budget:
    """A monthly spending budget: overall (per currency) or for one item."""

    scope: str  # overall | item
    currency: str
    amount: Decimal
    item_id: int | None = None
    warn_pct: Decimal = Decimal("80")
    critical_pct: Decimal = Decimal("100")
    id: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


def normalize_currency(text: str, field_name: str = "currency") -> str:
    value = (text or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", value):
        raise ValidationError(f"{field_name} must be a 3-letter code, got {text!r}")
    return value


def validate_usage(record: UsageRecord) -> UsageRecord:
    if record.amount is None:
        raise ValidationError("usage needs --amount")
    if record.amount < 0:
        raise ValidationError("usage amount must not be negative")
    record.unit = clean_text(record.unit, "unit", required=False)
    record.notes = clean_text(record.notes, "notes", required=False)
    record.external_id = clean_text(record.external_id, "external id", required=False)
    if record.external_id is not None and len(record.external_id) > 200:
        raise ValidationError("external id is too long (max 200 characters)")
    if record.cost is not None and record.cost < 0:
        raise ValidationError("cost must not be negative")
    if record.currency is not None:
        record.currency = record.currency.strip().upper() or None
    if record.currency is not None:
        record.currency = normalize_currency(record.currency)
    if record.cost is not None and record.currency is None:
        raise ValidationError("--cost needs --currency")
    if record.currency is not None and record.cost is None:
        raise ValidationError("--currency needs --cost")
    source = (record.source or "manual").strip().lower()
    if source not in USAGE_SOURCES:
        raise ValidationError(f"unknown source {record.source!r}; choose from {', '.join(USAGE_SOURCES)}")
    record.source = source
    if record.occurred_at is None or record.occurred_at.tzinfo is None:
        raise ValidationError("usage timestamp must include a time zone")
    return record


def validate_budget(budget: Budget) -> Budget:
    if budget.scope not in ("overall", "item"):
        raise ValidationError("budget scope must be overall or item")
    if budget.scope == "overall" and budget.item_id is not None:
        raise ValidationError("an overall budget cannot target an item")
    if budget.scope == "item" and budget.item_id is None:
        raise ValidationError("a per-item budget needs --item")
    budget.currency = normalize_currency(budget.currency)
    if budget.amount is None or budget.amount <= 0:
        raise ValidationError("budget amount must be greater than zero")
    for name in ("warn_pct", "critical_pct"):
        value = getattr(budget, name)
        if value is None or value <= 0:
            raise ValidationError(f"{name.replace('_pct', '')} threshold must be greater than zero")
    if budget.warn_pct > budget.critical_pct:
        raise ValidationError("warn threshold must not be greater than the critical threshold")
    return budget
