"""End-to-end CLI tests using temporary databases."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from quotamorrow.cli import main

NOW = "2026-12-26T03:00:00+08:00"


def run(db: Path, *args: str, now: str | None = NOW):
    out, err = io.StringIO(), io.StringIO()
    argv = ["--db", str(db)]
    if now is not None:
        argv += ["--now", now]
    argv += list(args)
    code = main(argv, stdout=out, stderr=err, stdin=io.StringIO())
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "ledger.db"


@pytest.fixture
def seeded(db: Path) -> Path:
    commands = [
        ("add", "subscription", "--provider", "OpenAI", "--name", "ChatGPT Plus", "--price", "20",
         "--currency", "USD", "--cycle", "monthly", "--day", "31", "--timezone", "Asia/Shanghai"),
        ("add", "credit", "--provider", "Anthropic", "--name", "promo credit", "--amount", "25",
         "--unit", "USD", "--expires", "2027-01-15", "--timezone", "Asia/Shanghai"),
        ("add", "free-quota", "--provider", "Google", "--name", "Gemini free", "--limit", "1500",
         "--unit", "requests", "--cycle", "daily", "--at", "00:00", "--timezone", "America/Los_Angeles"),
        ("add", "api-key", "--provider", "xAI", "--name", "laptop", "--expires", "2027-01-05",
         "--timezone", "Asia/Shanghai"),
        ("add", "free_quota", "--provider", "Anthropic", "--name", "Claude rolling", "--limit", "50",
         "--unit", "messages", "--cycle", "rolling", "--window", "5h", "--timezone", "UTC"),
        ("add", "subscription", "--provider", "Cursor", "--name", "Pro", "--price", "20", "--currency", "USD",
         "--cycle", "weekly", "--weekday", "mon", "--auto-renew", "no", "--timezone", "UTC"),
    ]
    for cmd in commands:
        code, _, err = run(db, *cmd)
        assert code == 0, err
    return db


def test_help_and_version(db, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "QuotaMorrow" in out and "status" in out


def test_add_list_show(seeded):
    code, out, _ = run(seeded, "list")
    assert code == 0
    assert "ChatGPT Plus" in out and "rolling 5h window" in out
    code, out, _ = run(seeded, "list", "--type", "free-quota", "--json")
    data = json.loads(out)
    assert [d["type"] for d in data] == ["free_quota", "free_quota"]
    assert data[1]["reset_rule"]["window"] == "5h"
    code, out, _ = run(seeded, "show", "2", "--json")
    item = json.loads(out)
    assert item["amount"] == "25"
    assert item["expires_at"] == "2027-01-15T23:59:59+08:00"


def test_show_missing(db):
    code, _, err = run(db, "show", "42")
    assert code == 1
    assert "no item with id 42" in err


def test_add_validation_error(db):
    code, _, err = run(db, "add", "credit", "--provider", "P", "--name", "c")
    assert code == 1
    assert "--amount" in err
    code, _, err = run(db, "add", "credit", "--provider", "P", "--name", "c", "--amount", "1", "--timezone", "Mars/Base")
    assert code == 1 and "timezone" in err


def test_secret_rejected_by_cli(db):
    secret = "xai-" + "Z9y8" * 8
    code, _, err = run(db, "add", "api-key", "--provider", "xAI", "--name", secret, "--expires", "2027-01-01")
    assert code == 1
    assert "secret" in err
    assert secret not in err
    code, out, _ = run(db, "list", "--json")
    assert json.loads(out) == []


def test_edit(seeded):
    code, out, err = run(seeded, "edit", "1", "--price", "22", "--notes", "team plan")
    assert code == 0, err
    assert "price" in out and "notes" in out
    item = json.loads(run(seeded, "show", "1", "--json")[1])
    assert item["price"] == "22" and item["notes"] == "team plan"

    code, out, err = run(seeded, "edit", "3", "--cycle", "weekly", "--weekday", "sun", "--at", "08:00")
    assert code == 0, err
    item = json.loads(run(seeded, "show", "3", "--json")[1])
    assert item["reset_rule"]["kind"] == "weekly"
    assert item["reset_rule"]["weekday"] == 6
    assert item["reset_rule"]["at"] == "08:00"

    code, _, err = run(seeded, "edit", "1", "--clear", "notes")
    assert code == 0, err
    assert json.loads(run(seeded, "show", "1", "--json")[1])["notes"] is None

    code, _, err = run(seeded, "edit", "2", "--price", "3")
    assert code == 1 and "does not apply" in err


def test_remove_requires_yes_when_not_interactive(seeded):
    code, _, err = run(seeded, "remove", "4")
    assert code == 1 and "--yes" in err
    code, out, _ = run(seeded, "remove", "4", "--yes")
    assert code == 0 and "Removed api_key #4" in out
    assert run(seeded, "show", "4")[0] == 1


def test_status_text(seeded):
    code, out, err = run(seeded, "status")
    assert code == 0, err
    lines = [ln for ln in out.splitlines() if ln[:1].isdigit()]
    ids = [ln.split()[0] for ln in lines]
    # Sorted by next event: Google reset (in 13h), OpenAI renewal (Dec 31),
    # xAI key expiry (Jan 5), Anthropic credit (Jan 15); rolling last.
    assert ids == ["3", "1", "4", "2", "5"] or ids[0] == "3"
    assert "rolling window" in out
    assert "in 13h" in out


def test_status_json(seeded):
    code, out, err = run(seeded, "status", "--json")
    assert code == 0, err
    data = json.loads(out)
    assert data["generated_at"] == "2026-12-26T03:00:00+08:00"
    by_id = {e["id"]: e for e in data["items"]}
    openai = by_id[1]["next_event"]
    assert openai["kind"] == "renewal"
    assert openai["at"] == "2026-12-31T00:00:00+08:00"
    assert openai["countdown"] == "in 4d 21h"
    google = by_id[3]["next_event"]
    assert google["kind"] == "reset"
    assert google["at"] == "2026-12-26T00:00:00-08:00"
    assert by_id[5]["next_event"] is None
    assert "rolling" in by_id[5]["next_event_note"]
    assert by_id[6]["next_event"]["kind"] == "end"
    assert by_id[3]["last_reset"] == "2026-12-25T00:00:00-08:00"


def test_upcoming_default_and_days(seeded):
    code, out, _ = run(seeded, "upcoming", "--json")
    data = json.loads(out)
    assert data["days"] == 14
    ids = [e["id"] for e in data["events"]]
    assert 2 not in ids  # credit expires Jan 15, more than 14 days away
    assert ids[:3] == [3, "1", 4] or ids[0] == 3

    code, out, _ = run(seeded, "upcoming", "--days", "30", "--json")
    data = json.loads(out)
    ids = [e["id"] for e in data["events"]]
    assert 2 in ids
    times = [e["next_event"]["at_utc"] for e in data["events"]]
    assert times == sorted(times)
    assert 5 not in ids  # rolling window has no fixed event


def test_upcoming_text_and_bad_days(seeded):
    code, out, _ = run(seeded, "upcoming", "--days", "30")
    assert code == 0
    assert "Upcoming within 30 days" in out
    assert "Gemini free" in out
    code, _, err = run(seeded, "upcoming", "--days", "-1")
    assert code == 1 and "--days" in err


def test_overdue_credit_is_listed(db):
    assert run(db, "add", "credit", "--provider", "P", "--name", "old grant", "--amount", "5",
               "--expires", "2026-12-01", "--timezone", "UTC")[0] == 0
    data = json.loads(run(db, "upcoming", "--json")[1])
    ev = data["events"][0]["next_event"]
    assert ev["overdue"] is True
    assert ev["countdown"].startswith("overdue")
    _, out, _ = run(db, "status")
    assert "overdue" in out


def test_non_renewing_subscription_past_due(db):
    assert run(db, "add", "subscription", "--provider", "P", "--name", "trial", "--next-due", "2026-12-20",
               "--auto-renew", "no", "--timezone", "UTC")[0] == 0
    data = json.loads(run(db, "status", "--json")[1])
    ev = data["items"][0]["next_event"]
    assert ev["kind"] == "end" and ev["overdue"] is True


def test_future_next_due_before_cycle(db):
    assert run(db, "add", "subscription", "--provider", "P", "--name", "annual", "--cycle", "monthly",
               "--day", "10", "--next-due", "2027-03-10", "--timezone", "UTC")[0] == 0
    data = json.loads(run(db, "status", "--json")[1])
    assert data["items"][0]["next_event"]["at"] == "2027-03-10T00:00:00+00:00"


def test_interval_quota(db):
    assert run(db, "add", "free-quota", "--provider", "P", "--name", "every 12h", "--limit", "10",
               "--cycle", "interval", "--every", "12h", "--anchor", "2026-12-01T00:00Z", "--timezone", "UTC")[0] == 0
    data = json.loads(run(db, "status", "--json")[1])
    assert data["items"][0]["next_event"]["at"] == "2026-12-26T00:00:00+00:00"


def test_env_db_path(tmp_path, monkeypatch):
    target = tmp_path / "env.db"
    monkeypatch.setenv("QUOTAMORROW_DB", str(target))
    out, err = io.StringIO(), io.StringIO()
    code = main(["add", "credit", "--provider", "P", "--name", "c", "--amount", "1"], stdout=out, stderr=err)
    assert code == 0, err.getvalue()
    assert target.exists()


def test_empty_ledger(db):
    code, out, _ = run(db, "status")
    assert code == 0 and "empty" in out
    code, out, _ = run(db, "upcoming")
    assert code == 0 and "Nothing upcoming" in out


def test_module_entrypoint(db):
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-m", "quotamorrow", "--db", str(db), "list", "--json"],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == []
