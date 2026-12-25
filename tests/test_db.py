"""Tests for storage, migrations, CRUD, validation and the secret guard."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from quotamorrow import db
from quotamorrow.models import (
    Item,
    ValidationError,
    find_secret,
    parse_duration,
    parse_user_datetime,
    system_timezone_name,
    validate_item,
)

UTC = timezone.utc


@pytest.fixture
def conn(tmp_path: Path):
    c = db.connect(tmp_path / "ledger.db")
    yield c
    c.close()


def fake(prefix: str, n: int = 32) -> str:
    """Build a secret-shaped string at runtime so no key-like literal is committed."""
    return prefix + "A1b2" * (n // 4 + 1)


# -- schema / migrations ---------------------------------------------------


def test_fresh_database_gets_current_schema(conn):
    assert db.schema_version(conn) == db.SCHEMA_VERSION
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "items" in tables


def test_migrate_is_idempotent(conn):
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert db.migrate(conn) == db.SCHEMA_VERSION


def test_migrate_from_version_zero(tmp_path):
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 0
    raw.close()
    c = db.connect(path)
    assert db.schema_version(c) == db.SCHEMA_VERSION
    c.close()


def test_newer_schema_is_rejected(tmp_path):
    path = tmp_path / "future.db"
    raw = sqlite3.connect(path)
    raw.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
    raw.close()
    with pytest.raises(db.LedgerError, match="newer"):
        db.connect(path)


def test_schema_has_no_secret_column(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert not any("secret" in c or "token" in c or c == "key" or "api_key_value" in c for c in cols)


def test_data_survives_reconnect(tmp_path):
    path = tmp_path / "ledger.db"
    c = db.connect(path)
    db.add_item(c, Item(type="credit", provider="P", name="grant", amount=Decimal("10"), unit="USD"))
    c.close()
    c = db.connect(path)
    items = db.list_items(c)
    assert len(items) == 1 and items[0].amount == Decimal("10")
    c.close()


# -- default path ----------------------------------------------------------


def test_default_path_linux(tmp_path):
    assert db.default_db_path("linux", {}, tmp_path) == tmp_path / ".local" / "share" / "quotamorrow" / "ledger.db"
    xdg = tmp_path / "xdg"
    assert db.default_db_path("linux", {"XDG_DATA_HOME": str(xdg)}, tmp_path) == xdg / "quotamorrow" / "ledger.db"
    # Relative XDG_DATA_HOME is ignored, per the XDG spec.
    assert db.default_db_path("linux", {"XDG_DATA_HOME": "rel"}, tmp_path) == tmp_path / ".local" / "share" / "quotamorrow" / "ledger.db"


def test_default_path_macos_and_windows(tmp_path):
    assert db.default_db_path("darwin", {}, tmp_path) == tmp_path / "Library" / "Application Support" / "quotamorrow" / "ledger.db"
    local = tmp_path / "Local"
    assert db.default_db_path("win32", {"LOCALAPPDATA": str(local)}, tmp_path) == local / "quotamorrow" / "ledger.db"
    assert db.default_db_path("win32", {}, tmp_path) == tmp_path / "AppData" / "Local" / "quotamorrow" / "ledger.db"


def test_env_override(tmp_path):
    assert db.default_db_path("linux", {"QUOTAMORROW_DB": str(tmp_path / "x.db")}, tmp_path) == tmp_path / "x.db"
    assert db.resolve_db_path(str(tmp_path / "cli.db")) == tmp_path / "cli.db"


# -- CRUD for all four types ----------------------------------------------


def subscription() -> Item:
    return Item(
        type="subscription", provider="OpenAI", name="ChatGPT Plus", price=Decimal("20.00"),
        currency="usd", cycle_kind="monthly", cycle_day=31,
        cycle_at=datetime(2026, 1, 1, 9, 30).time(), timezone="Asia/Shanghai",
    )


def test_crud_subscription(conn):
    saved = db.add_item(conn, subscription())
    assert saved.id == 1
    assert saved.currency == "USD"
    assert saved.auto_renew is True
    assert saved.price == Decimal("20.00")
    assert saved.cycle_at.strftime("%H:%M") == "09:30"
    assert saved.created_at is not None and saved.created_at.tzinfo is not None

    saved.price = Decimal("25")
    saved.auto_renew = False
    updated = db.update_item(conn, saved)
    assert updated.price == Decimal("25")
    assert updated.auto_renew is False
    assert updated.created_at == saved.created_at

    removed = db.delete_item(conn, saved.id)
    assert removed.name == "ChatGPT Plus"
    assert db.list_items(conn) == []
    with pytest.raises(db.ItemNotFound):
        db.get_item(conn, saved.id)


def test_crud_credit(conn):
    expires = datetime(2027, 1, 15, 23, 59, 59, tzinfo=timezone(timedelta(hours=8)))
    saved = db.add_item(conn, Item(
        type="credit", provider="Anthropic", name="promo", amount=Decimal("25.5"),
        unit="USD", expires_at=expires, timezone="Asia/Shanghai", notes="granted",
    ))
    got = db.get_item(conn, saved.id)
    assert got.amount == Decimal("25.5")
    assert got.expires_at == expires
    assert got.notes == "granted"
    got.expires_at = None
    assert db.update_item(conn, got).expires_at is None


def test_crud_free_quota_interval_and_rolling(conn):
    anchor = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    a = db.add_item(conn, Item(
        type="free_quota", provider="P", name="interval", limit_amount=Decimal("100"),
        unit="requests", cycle_kind="interval", cycle_every=timedelta(hours=12), cycle_anchor=anchor,
    ))
    b = db.add_item(conn, Item(
        type="free_quota", provider="P", name="rolling", limit_amount=Decimal("50"),
        unit="messages", cycle_kind="rolling", cycle_window=timedelta(hours=5),
    ))
    ga, gb = db.get_item(conn, a.id), db.get_item(conn, b.id)
    assert ga.cycle_every == timedelta(hours=12) and ga.cycle_anchor == anchor
    assert gb.cycle_window == timedelta(hours=5)
    assert [i.name for i in db.list_items(conn, "free-quota")] == ["interval", "rolling"]


def test_crud_api_key_label_only(conn):
    saved = db.add_item(conn, Item(
        type="api_key", provider="xAI", name="laptop", timezone="UTC",
        expires_at=datetime(2027, 2, 1, tzinfo=UTC),
    ))
    got = db.get_item(conn, saved.id)
    assert got.type == "api_key" and got.name == "laptop"
    db.delete_item(conn, got.id)
    with pytest.raises(db.ItemNotFound):
        db.delete_item(conn, got.id)


def test_list_filters_by_type(conn):
    db.add_item(conn, subscription())
    db.add_item(conn, Item(type="credit", provider="A", name="c", amount=Decimal("1")))
    assert [i.type for i in db.list_items(conn, "subscription")] == ["subscription"]
    assert len(db.list_items(conn)) == 2


def test_update_missing_item(conn):
    item = subscription()
    item.id = 99
    with pytest.raises(db.ItemNotFound):
        db.update_item(conn, item)


# -- validation ------------------------------------------------------------


def test_type_specific_fields_rejected():
    with pytest.raises(ValidationError, match="does not apply"):
        validate_item(Item(type="credit", provider="P", name="c", amount=Decimal("1"), price=Decimal("2")))
    with pytest.raises(ValidationError, match="does not apply"):
        validate_item(Item(type="api_key", provider="P", name="k", expires_at=datetime(2027, 1, 1, tzinfo=UTC), cycle_kind="daily"))


@pytest.mark.parametrize(
    "item, message",
    [
        (Item(type="credit", provider="P", name="c"), "--amount"),
        (Item(type="free_quota", provider="P", name="q", cycle_kind="daily"), "--limit"),
        (Item(type="free_quota", provider="P", name="q", limit_amount=Decimal("1")), "reset rule"),
        (Item(type="api_key", provider="P", name="k"), "--expires"),
        (Item(type="subscription", provider="P", name="s"), "billing cycle"),
        (Item(type="subscription", provider="P", name="s", cycle_kind="weekly"), "--weekday"),
        (Item(type="subscription", provider="P", name="s", cycle_kind="monthly", cycle_day=32), "between 1 and 31"),
        (Item(type="free_quota", provider="P", name="q", limit_amount=Decimal("1"), cycle_kind="interval", cycle_every=timedelta(hours=1)), "--anchor"),
        (Item(type="free_quota", provider="P", name="q", limit_amount=Decimal("1"), cycle_kind="rolling"), "--window"),
        (Item(type="free_quota", provider="P", name="q", limit_amount=Decimal("1"), cycle_kind="daily", cycle_window=timedelta(hours=1)), "does not apply"),
        (Item(type="credit", provider="P", name="c", amount=Decimal("1"), timezone="Mars/Base"), "timezone"),
        (Item(type="credit", provider="", name="c", amount=Decimal("1")), "provider"),
        (Item(type="widget", provider="P", name="c"), "unknown item type"),
    ],
)
def test_validation_errors(item, message):
    with pytest.raises(ValidationError, match=message):
        validate_item(item)


def test_monthly_day_defaults_from_next_due():
    item = Item(
        type="subscription", provider="P", name="s", cycle_kind="monthly", timezone="Asia/Shanghai",
        next_due=datetime(2026, 1, 30, 20, 0, tzinfo=UTC),  # Jan 31 in Shanghai
    )
    assert validate_item(item).cycle_day == 31


def test_negative_amount_rejected():
    from quotamorrow.models import parse_decimal

    with pytest.raises(ValidationError):
        parse_decimal("-1", "amount")
    with pytest.raises(ValidationError):
        parse_decimal("abc", "amount")


# -- secret guard ----------------------------------------------------------


@pytest.mark.parametrize(
    "prefix",
    ["sk-", "sk-proj-", "AIza", "ghp_", "github_pat_", "xai-"],
)
def test_secret_patterns_detected(prefix):
    assert find_secret("label " + fake(prefix)) is not None


def test_ordinary_labels_are_not_flagged():
    for text in ["laptop", "task-runner", "desk-setup", "sk-short", "my xai account", "AIza"]:
        assert find_secret(text) is None


@pytest.mark.parametrize("field", ["name", "notes", "provider"])
def test_secret_guard_blocks_storage(conn, field):
    item = Item(type="api_key", provider="P", name="laptop", expires_at=datetime(2027, 1, 1, tzinfo=UTC))
    setattr(item, field, fake("sk-"))
    with pytest.raises(ValidationError, match="secret"):
        db.add_item(conn, item)
    assert db.list_items(conn) == []


def test_secret_guard_on_update(conn):
    saved = db.add_item(conn, Item(type="credit", provider="P", name="c", amount=Decimal("1")))
    saved.notes = fake("ghp_", 36)
    with pytest.raises(ValidationError, match="secret"):
        db.update_item(conn, saved)
    assert db.get_item(conn, saved.id).notes is None


# -- parsing ---------------------------------------------------------------


def test_parse_user_datetime_rules():
    midnight = parse_user_datetime("2027-01-15", "Asia/Shanghai")
    assert midnight == datetime(2027, 1, 15, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    end = parse_user_datetime("2027-01-15", "Asia/Shanghai", date_only_end_of_day=True)
    assert end.hour == 23 and end.minute == 59 and end.second == 59
    naive = parse_user_datetime("2027-01-15T08:30", "America/New_York")
    assert naive.utcoffset() == timedelta(hours=-5)
    absolute = parse_user_datetime("2027-01-15T08:30Z", "Asia/Shanghai")
    assert absolute.utcoffset() == timedelta(0)
    with pytest.raises(ValidationError):
        parse_user_datetime("15/01/2027", "UTC")
    with pytest.raises(ValidationError):
        parse_user_datetime("2027-02-30", "UTC")


def test_parse_duration():
    assert parse_duration("5h") == timedelta(hours=5)
    assert parse_duration("7d") == timedelta(days=7)
    assert parse_duration("1w") == timedelta(weeks=1)
    assert parse_duration("30m") == timedelta(minutes=30)
    with pytest.raises(ValidationError):
        parse_duration("5h", allowed_units="dw")
    with pytest.raises(ValidationError):
        parse_duration("0h")
    with pytest.raises(ValidationError):
        parse_duration("soon")


def test_system_timezone_from_tz_env(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    assert system_timezone_name() == "Europe/Berlin"
    monkeypatch.setenv("TZ", "Not/AZone")
    assert system_timezone_name()  # falls back without raising
