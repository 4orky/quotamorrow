"""Tests for M2: schema v2, usage, import, budgets, check, export and demo."""

from __future__ import annotations

import io
import json
import sqlite3
from pathlib import Path

import pytest

from quotamorrow import db
from quotamorrow.cli import main

NOW = "2026-12-26T03:00:00+08:00"


def run(db_path: Path, *args: str, now: str | None = NOW):
    out, err = io.StringIO(), io.StringIO()
    argv = ["--db", str(db_path)]
    if now is not None:
        argv += ["--now", now]
    argv += list(args)
    code = main(argv, stdout=out, stderr=err, stdin=io.StringIO())
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def ledger(tmp_path: Path) -> Path:
    path = tmp_path / "ledger.db"
    cmds = [
        ("add", "subscription", "--provider", "OpenAI", "--name", "Plus", "--price", "20", "--currency", "USD",
         "--cycle", "monthly", "--day", "31", "--timezone", "Asia/Shanghai"),
        ("add", "credit", "--provider", "Anthropic", "--name", "promo", "--amount", "25", "--unit", "USD",
         "--expires", "2027-01-15", "--timezone", "Asia/Shanghai"),
        ("add", "free-quota", "--provider", "Google", "--name", "Gemini", "--limit", "1000", "--unit", "requests",
         "--cycle", "daily", "--at", "00:00", "--timezone", "UTC"),
        ("add", "free-quota", "--provider", "Anthropic", "--name", "rolling", "--limit", "50", "--unit", "messages",
         "--cycle", "rolling", "--window", "5h", "--timezone", "UTC"),
        ("add", "api-key", "--provider", "xAI", "--name", "laptop", "--expires", "2027-06-01", "--timezone", "UTC"),
    ]
    for c in cmds:
        code, _, err = run(path, *c)
        assert code == 0, err
    return path


def make_v1(path: Path) -> None:
    """Create a real schema-v1 database using the v1 migration only."""
    raw = sqlite3.connect(path)
    raw.executescript(db._MIGRATION_1)
    raw.execute("PRAGMA user_version = 1")
    raw.execute(
        "INSERT INTO items (type, provider, name, timezone, amount, unit, expires_at, created_at, updated_at) "
        "VALUES ('credit', 'Anthropic', 'promo', 'UTC', '25', 'USD', '2027-01-15T23:59:59+00:00', "
        "'2026-12-01T00:00:00+00:00', '2026-12-01T00:00:00+00:00')"
    )
    raw.commit()
    raw.close()


def test_v1_database_upgrades_to_v2_and_keeps_items(tmp_path):
    path = tmp_path / "v1.db"
    make_v1(path)
    raw = sqlite3.connect(path)
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 1
    tables = {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "usage_records" not in tables and "budgets" not in tables
    raw.close()

    conn = db.connect(path)
    assert db.schema_version(conn) == 2
    items = db.list_items(conn)
    assert len(items) == 1 and items[0].name == "promo" and str(items[0].amount) == "25"
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"items", "usage_records", "budgets"} <= tables
    conn.close()

    code, out, err = run(path, "usage", "add", "--item", "1", "--amount", "2")
    assert code == 0, err
    code, out, _ = run(path, "status", "--json")
    assert json.loads(out)["items"][0]["usage"]["used"] == "2"


def test_usage_tables_have_no_secret_columns(ledger):
    conn = db.connect(ledger)
    for table in ("usage_records", "budgets"):
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        assert not any("secret" in c or "token" in c or c == "key" for c in cols)
    conn.close()


def test_usage_add_and_list_filters(ledger):
    code, out, err = run(ledger, "usage", "add", "--item", "3", "--amount", "120", "--at", "2026-12-26T02:00+08:00",
                         "--cost", "0.5", "--currency", "usd", "--notes", "batch")
    assert code == 0, err
    assert "Recorded usage #1" in out
    code, _, err = run(ledger, "usage", "add", "--item", "Google/Gemini", "--amount", "30", "--at", "2026-12-20T01:00Z")
    assert code == 0, err
    code, _, err = run(ledger, "usage", "add", "--item", "2", "--amount", "4", "--unit", "USD")
    assert code == 0, err

    data = json.loads(run(ledger, "usage", "list", "--json")[1])
    assert len(data) == 3
    paid = next(d for d in data if d["cost"] is not None)
    assert paid["currency"] == "USD" and paid["cost"] == "0.5"
    assert paid["unit"] == "requests"  # defaulted from the item
    assert {d["source"] for d in data} == {"manual"}

    data = json.loads(run(ledger, "usage", "list", "--item", "3", "--json")[1])
    assert [d["amount"] for d in data] == ["30", "120"]
    data = json.loads(run(ledger, "usage", "list", "--since", "2026-12-25", "--json")[1])
    assert len(data) == 2
    data = json.loads(run(ledger, "usage", "list", "--until", "2026-12-20", "--json")[1])
    assert [d["amount"] for d in data] == ["30"]
    code, out, _ = run(ledger, "usage", "list")
    assert code == 0 and "Google / Gemini" in out


def test_usage_add_errors(ledger):
    code, _, err = run(ledger, "usage", "add", "--item", "99", "--amount", "1")
    assert code == 1 and "no item with id 99" in err
    code, _, err = run(ledger, "usage", "add", "--item", "3", "--amount", "1", "--cost", "2")
    assert code == 1 and "currency" in err
    code, _, err = run(ledger, "usage", "add", "--item", "3", "--amount", "-1")
    assert code == 1


@pytest.mark.parametrize("field", ["notes", "unit"])
def test_usage_secret_guard(ledger, field):
    secret = "sk-" + "Q7w8" * 6
    args = ["usage", "add", "--item", "3", "--amount", "1", f"--{field}", secret]
    code, _, err = run(ledger, *args)
    assert code == 1 and "secret" in err and secret not in err
    assert json.loads(run(ledger, "usage", "list", "--json")[1]) == []


def test_removing_item_cascades_usage_and_budget(ledger):
    assert run(ledger, "usage", "add", "--item", "3", "--amount", "5")[0] == 0
    assert run(ledger, "budget", "set", "--item", "3", "--amount", "10", "--currency", "USD")[0] == 0
    assert run(ledger, "remove", "3", "--yes")[0] == 0
    assert json.loads(run(ledger, "usage", "list", "--json")[1]) == []
    assert json.loads(run(ledger, "budget", "list", "--json")[1]) == []


CSV = """item,amount,unit,at,cost,currency,notes
3,100,requests,2026-12-26T01:00:00Z,0.20,USD,imported
3,100,requests,2026-12-26T01:00:00Z,0.20,USD,imported
Google/Gemini,50,requests,2026-12-26T02:00:00Z,,,
"""


def test_csv_import_dry_run_and_idempotent(ledger, tmp_path):
    f = tmp_path / "usage.csv"
    f.write_text(CSV, encoding="utf-8")
    code, out, err = run(ledger, "usage", "import", str(f), "--dry-run")
    assert code == 0, err
    assert "Dry run" in out and "would insert 3" in out and "skipped 0" in out
    assert json.loads(run(ledger, "usage", "list", "--json")[1]) == []

    code, out, err = run(ledger, "usage", "import", str(f))
    assert code == 0, err
    assert "inserted 3" in out
    code, out, _ = run(ledger, "usage", "import", str(f))
    assert "inserted 0" in out and "skipped 3 duplicate" in out
    data = json.loads(run(ledger, "usage", "list", "--json")[1])
    assert len(data) == 3
    assert {d["source"] for d in data} == {"import"}


def test_json_import_with_mapping_and_external_id(ledger, tmp_path):
    f = tmp_path / "usage.json"
    f.write_text(json.dumps({"records": [
        {"Service": 3, "Qty": 10, "When": "2026-12-26T03:00:00Z", "Ref": "req-1"},
        {"Service": "rolling", "Qty": 5, "When": "2026-12-25T18:00:00Z", "Ref": "req-2"},
    ]}), encoding="utf-8")
    args = ("usage", "import", str(f), "--map", "item=Service", "--map", "amount=Qty",
            "--at-column", "When", "--id-column", "Ref")
    code, out, err = run(ledger, *args)
    assert code == 0, err
    assert "inserted 2" in out
    # Updated for the v0.1.1 fix: the same external id with a changed amount is a
    # conflict (it used to be skipped silently as a duplicate), so nothing is written.
    f.write_text(json.dumps([
        {"Service": 3, "Qty": 11, "When": "2026-12-26T03:00:00Z", "Ref": "req-1"},
        {"Service": "rolling", "Qty": 5, "When": "2026-12-25T18:00:00Z", "Ref": "req-2"},
        {"Service": "rolling", "Qty": 1, "When": "2026-12-25T18:30:00Z", "Ref": "req-3"},
    ]), encoding="utf-8")
    code, out, err = run(ledger, *args)
    assert code == 1 and "conflict" in err and "req-1" in err
    data = json.loads(run(ledger, "usage", "list", "--json")[1])
    assert sorted(d["external_id"] for d in data) == ["req-1", "req-2"]
    assert [d["amount"] for d in data if d["external_id"] == "req-1"] == ["10"]


def test_import_default_item_and_errors(ledger, tmp_path):
    f = tmp_path / "noitem.csv"
    f.write_text("amount,timestamp\n7,2026-12-26T01:00:00Z\n", encoding="utf-8")
    code, out, err = run(ledger, "usage", "import", str(f), "--item", "3")
    assert code == 0, err
    assert "inserted 1" in out

    bad = tmp_path / "bad.csv"
    bad.write_text("item,amount,at\n3,5,2026-12-26T01:00:00Z\n3,oops,2026-12-26T01:00:00Z\n", encoding="utf-8")
    code, _, err = run(ledger, "usage", "import", str(bad))
    assert code == 1 and "row 3" in err
    # Nothing from the bad file is written.
    assert len(json.loads(run(ledger, "usage", "list", "--json")[1])) == 1

    secret = tmp_path / "secret.csv"
    token = "ghp_" + "A1b2" * 9
    secret.write_text(f"item,amount,at,notes\n3,5,2026-12-26T01:00:00Z,{token}\n", encoding="utf-8")
    code, _, err = run(ledger, "usage", "import", str(secret))
    assert code == 1 and "secret" in err and token not in err

    code, _, err = run(ledger, "usage", "import", str(tmp_path / "missing.csv"))
    assert code == 1 and "not found" in err


def test_rolling_window_roll_off(ledger):
    # now = 2026-12-25T19:00Z; 5h window starts after 14:00Z.
    for at, amount in (("2026-12-25T13:00Z", "9"), ("2026-12-25T14:00Z", "7"),
                       ("2026-12-25T16:30Z", "12"), ("2026-12-25T18:10Z", "18")):
        assert run(ledger, "usage", "add", "--item", "4", "--amount", amount, "--at", at)[0] == 0
    data = json.loads(run(ledger, "status", "--json")[1])
    rolling = next(e for e in data["items"] if e["id"] == 4)
    # 13:00Z and exactly 14:00Z have aged out.
    assert rolling["usage"]["used"] == "30"
    assert rolling["usage"]["remaining"] == "20"
    assert rolling["usage"]["rolls_off_at"] == "2026-12-25T21:30:00+00:00"
    assert rolling["next_event"]["kind"] == "roll_off"
    assert rolling["next_event"]["countdown"] == "in 2h 30m"
    _, out, _ = run(ledger, "status")
    assert "rolls off" in out


def test_cycle_usage_resets_and_credit_remaining(ledger):
    # Daily reset at 00:00 UTC: yesterday's usage does not count today.
    assert run(ledger, "usage", "add", "--item", "3", "--amount", "900", "--at", "2026-12-25T23:00Z")[0] == 0
    assert run(ledger, "usage", "add", "--item", "3", "--amount", "850", "--at", "2026-12-26T02:30+08:00")[0] == 0
    assert run(ledger, "usage", "add", "--item", "2", "--amount", "20", "--unit", "USD", "--at", "2026-12-01")[0] == 0
    data = json.loads(run(ledger, "status", "--json")[1])
    by_id = {e["id"]: e for e in data["items"]}
    assert by_id[3]["usage"]["used"] == "850"
    assert by_id[3]["usage"]["remaining"] == "150"
    assert by_id[3]["usage"]["used_pct"] == 85.0
    assert by_id[2]["usage"]["used"] == "20"
    assert by_id[2]["usage"]["remaining"] == "5"


def test_budgets_thresholds(ledger):
    code, out, err = run(ledger, "budget", "set", "--overall", "--amount", "10", "--currency", "USD")
    assert code == 0, err
    code, out, err = run(ledger, "budget", "set", "--item", "1", "--amount", "20", "--currency", "USD", "--warn", "50")
    assert code == 0, err
    assert run(ledger, "usage", "add", "--item", "1", "--amount", "1", "--cost", "8.5", "--currency", "USD",
               "--at", "2026-12-05")[0] == 0
    assert run(ledger, "usage", "add", "--item", "1", "--amount", "1", "--cost", "4", "--currency", "USD",
               "--at", "2026-11-20")[0] == 0  # previous month, ignored
    budgets = {b["scope"]: b for b in json.loads(run(ledger, "budget", "list", "--json")[1])}
    assert budgets["overall"]["spent"] == "8.5"
    assert budgets["overall"]["level"] == "warn"
    assert budgets["overall"]["warn_pct"] == "80"
    assert budgets["item"]["level"] == "ok"
    assert budgets["item"]["warn_pct"] == "50"

    # Update overall budget in place.
    code, out, _ = run(ledger, "budget", "set", "--overall", "--amount", "8", "--currency", "USD")
    assert "Updated budget" in out
    budgets = json.loads(run(ledger, "budget", "list", "--json")[1])
    assert len(budgets) == 2
    assert next(b for b in budgets if b["scope"] == "overall")["level"] == "exceeded"

    status = json.loads(run(ledger, "status", "--json")[1])
    item1 = next(e for e in status["items"] if e["id"] == 1)
    assert item1["budget"]["level"] == "ok"
    _, out, _ = run(ledger, "status")
    assert "Budgets (current month)" in out

    code, _, err = run(ledger, "budget", "set", "--overall", "--item", "1", "--amount", "1", "--currency", "USD")
    assert code == 1
    code, _, err = run(ledger, "budget", "set", "--overall", "--amount", "1", "--currency", "USD", "--warn", "90", "--critical", "80")
    assert code == 1 and "warn" in err

    assert run(ledger, "budget", "remove", "--item", "1")[0] == 0
    assert run(ledger, "budget", "remove", "--overall", "--currency", "USD")[0] == 0
    assert json.loads(run(ledger, "budget", "list", "--json")[1]) == []


def test_check_exit_codes(ledger):
    # Horizon 0 days: nothing overdue, no usage, no budgets -> quiet success.
    code, out, err = run(ledger, "check", "--days", "0")
    assert code == 0 and out == "" and err == ""
    code, out, _ = run(ledger, "check", "--days", "0", "--json")
    # Updated for the v0.1.1 fix: check --json always prints a JSON document.
    assert code == 0
    quiet = json.loads(out)
    assert quiet["needs_attention"] is False and quiet["alerts"] == []

    code, out, _ = run(ledger, "check")  # default 7 days catches resets/renewals
    assert code == 1
    assert "renews" in out

    assert run(ledger, "usage", "add", "--item", "3", "--amount", "1000", "--at", "2026-12-26T02:00+08:00")[0] == 0
    code, out, _ = run(ledger, "check", "--days", "0", "--json")
    assert code == 1
    data = json.loads(out)
    assert data["needs_attention"] is True
    assert any(a["kind"] == "quota_exhausted" and a["item_id"] == 3 for a in data["alerts"])

    code, _, err = run(ledger, "check", "--days", "-1")
    assert code == 1 and "--days" in err


def test_check_reports_overdue_and_budget(ledger):
    assert run(ledger, "add", "credit", "--provider", "X", "--name", "old", "--amount", "5", "--unit", "USD",
               "--expires", "2026-12-01", "--timezone", "UTC")[0] == 0
    assert run(ledger, "budget", "set", "--overall", "--amount", "5", "--currency", "USD")[0] == 0
    assert run(ledger, "usage", "add", "--item", "1", "--amount", "1", "--cost", "5", "--currency", "USD")[0] == 0
    code, out, _ = run(ledger, "check", "--days", "0", "--json")
    assert code == 1
    kinds = {a["kind"] for a in json.loads(out)["alerts"]}
    assert "overdue" in kinds and "budget_exceeded" in kinds


def test_export_formats(ledger, tmp_path):
    assert run(ledger, "usage", "add", "--item", "3", "--amount", "10", "--at", "2026-12-26T02:00+08:00")[0] == 0
    assert run(ledger, "budget", "set", "--overall", "--amount", "50", "--currency", "USD")[0] == 0

    code, out, err = run(ledger, "export", "--format", "json")
    assert code == 0, err
    data = json.loads(out)
    assert len(data["items"]) == 5 and data["budgets"][0]["currency"] == "USD"
    assert next(e for e in data["items"] if e["id"] == 3)["usage"]["used"] == "10"

    code, out, _ = run(ledger, "export", "--format", "csv")
    lines = out.strip().splitlines()
    assert lines[0].startswith("section,id,")
    assert sum(1 for ln in lines if ln.startswith("item,")) == 5
    assert sum(1 for ln in lines if ln.startswith("budget,")) == 1

    target = tmp_path / "out" / "ledger.md"
    code, out, err = run(ledger, "export", "--format", "markdown", "--output", str(target))
    assert code == 0, err
    text = target.read_text(encoding="utf-8")
    assert text.startswith("# QuotaMorrow export")
    assert "| ID | Type |" in text and "## Budgets" in text
    assert "overall" in text


def test_demo_is_isolated_and_deterministic(tmp_path, monkeypatch):
    real = tmp_path / "real.db"
    monkeypatch.setenv("QUOTAMORROW_DB", str(real))
    out, err = io.StringIO(), io.StringIO()
    code = main(["demo"], stdout=out, stderr=err, stdin=io.StringIO())
    assert code == 0, err.getvalue()
    text = out.getvalue()
    assert "dummy data" in text
    assert "rolls off" in text
    assert "(exit code 1)" in text
    assert "# QuotaMorrow export" in text
    assert "import #1: 2 row(s) read from demo-usage.csv: inserted 2, skipped 0 duplicate(s)" in text
    assert "import #2: 2 row(s) read from demo-usage.csv: inserted 0, skipped 2 duplicate(s)" in text
    assert not real.exists()

    out2 = io.StringIO()
    assert main(["--now", NOW, "demo"], stdout=out2, stderr=io.StringIO(), stdin=io.StringIO()) == 0
    assert out2.getvalue() == text


def test_no_network_imports():
    import quotamorrow.importer, quotamorrow.demo, quotamorrow.exporter, quotamorrow.alerts, quotamorrow.summary
    import inspect

    for mod in (quotamorrow.importer, quotamorrow.demo, quotamorrow.exporter, quotamorrow.alerts, quotamorrow.summary):
        src = inspect.getsource(mod)
        for banned in ("urllib", "http.client", "import socket", "import requests"):
            assert banned not in src


# --------------------------------------------------------------------------
# M3: check excludes routine free-quota resets by default
# --------------------------------------------------------------------------

@pytest.fixture
def daily_only(tmp_path: Path) -> Path:
    """A ledger whose only upcoming events are routine free-quota resets."""
    path = tmp_path / "daily.db"
    cmds = [
        ("add", "free-quota", "--provider", "Google", "--name", "Gemini", "--limit", "1000", "--unit", "requests",
         "--cycle", "daily", "--at", "00:00", "--timezone", "UTC"),
        ("add", "free-quota", "--provider", "Mistral", "--name", "weekly", "--limit", "100", "--unit", "requests",
         "--cycle", "weekly", "--weekday", "mon", "--timezone", "Europe/Paris"),
    ]
    for c in cmds:
        code, _, err = run(path, *c)
        assert code == 0, err
    return path


def test_check_default_ignores_routine_resets(daily_only):
    code, out, err = run(daily_only, "check")
    assert code == 0 and out == "" and err == ""
    code, out, _ = run(daily_only, "check", "--json")
    # Updated for the v0.1.1 fix: check --json always prints a JSON document.
    assert code == 0
    quiet = json.loads(out)
    assert quiet["needs_attention"] is False and quiet["alerts"] == []


def test_check_include_resets_reports_resets(daily_only):
    code, out, _ = run(daily_only, "check", "--include-resets")
    assert code == 1
    assert out.count("resets") == 2

    code, out, _ = run(daily_only, "check", "--include-resets", "--json")
    assert code == 1
    data = json.loads(out)
    assert data["include_resets"] is True
    assert {a["event"] for a in data["alerts"]} == {"reset"}


def test_check_default_keeps_renewals_overdue_limits_and_budgets(ledger):
    code, out, _ = run(ledger, "check", "--json")
    assert code == 1
    data = json.loads(out)
    assert data["include_resets"] is False
    events = [a.get("event") for a in data["alerts"] if a["kind"] == "upcoming"]
    assert "renewal" in events
    assert "reset" not in events

    # Near-limit quota still alerts even though its reset is not reported.
    assert run(ledger, "usage", "add", "--item", "3", "--amount", "850", "--at", "2026-12-26T02:00+08:00")[0] == 0
    # Overdue credit.
    assert run(ledger, "add", "credit", "--provider", "X", "--name", "old", "--amount", "5", "--unit", "USD",
               "--expires", "2026-12-01", "--timezone", "UTC")[0] == 0
    # Budget warning.
    assert run(ledger, "budget", "set", "--overall", "--amount", "5", "--currency", "USD")[0] == 0
    assert run(ledger, "usage", "add", "--item", "1", "--amount", "1", "--cost", "4.5", "--currency", "USD")[0] == 0
    code, out, _ = run(ledger, "check", "--json")
    assert code == 1
    kinds = {a["kind"] for a in json.loads(out)["alerts"]}
    assert {"quota_near_limit", "overdue", "budget_warn"} <= kinds
    assert "upcoming" in kinds


def test_demo_shows_default_and_include_resets_check():
    out = io.StringIO()
    assert main(["--now", NOW, "demo"], stdout=out, stderr=io.StringIO(), stdin=io.StringIO()) == 0
    text = out.getvalue()
    default_part = text.split("$ quotamorrow check --days 7\n", 1)[1].split("$ quotamorrow check --days 7 --include-resets", 1)[0]
    resets_part = text.split("$ quotamorrow check --days 7 --include-resets\n", 1)[1].split("$ quotamorrow export", 1)[0]
    assert "resets" not in default_part and "renews" in default_part
    assert resets_part.count(": resets ") == 3
    assert default_part.count("(exit code 1)") == 1 and resets_part.count("(exit code 1)") == 1
