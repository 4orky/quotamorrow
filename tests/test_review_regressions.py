"""Regression tests for the v0.1.1 review fixes, through the real CLI entrypoint.

Every test runs `python -m quotamorrow` in a subprocess against a temporary
ledger, so argument parsing, stream encoding and exit codes are exercised the
way a user or script sees them. All data is fictional.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

NOW = "2026-12-26T03:00:00+08:00"


def cli(db: Path | None, *args: str, cwd: Path | None = None, env_extra: dict | None = None, now: str | None = NOW):
    env = dict(os.environ)
    src = str(Path(__file__).resolve().parent.parent / "src")
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.pop("QUOTAMORROW_DB", None)
    if env_extra:
        env.update(env_extra)
    argv = [sys.executable, "-m", "quotamorrow"]
    if db is not None:
        argv += ["--db", str(db)]
    if now is not None:
        argv += ["--now", now]
    argv += list(args)
    return subprocess.run(argv, capture_output=True, cwd=cwd, env=env, check=False)


def text(proc) -> tuple[str, str]:
    return proc.stdout.decode("utf-8", "replace"), proc.stderr.decode("utf-8", "replace")


def ok(db: Path, *args: str, **kw) -> str:
    proc = cli(db, *args, **kw)
    out, err = text(proc)
    assert proc.returncode == 0, err
    return out


@pytest.fixture
def ledger(tmp_path: Path) -> Path:
    path = tmp_path / "ledger.db"
    ok(path, "add", "free-quota", "--provider", "Google", "--name", "Gemini", "--limit", "100",
       "--unit", "requests", "--cycle", "daily", "--timezone", "UTC")
    ok(path, "add", "credit", "--provider", "Anthropic", "--name", "promo", "--amount", "25",
       "--unit", "USD", "--expires", "2027-01-15", "--timezone", "UTC")
    ok(path, "usage", "add", "--item", "1", "--amount", "10", "--at", "2026-12-25T18:00:00Z")
    return path


def usage_rows(db: Path) -> list[tuple]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute("SELECT id, item_id, amount, unit, external_id FROM usage_records ORDER BY id").fetchall()
    finally:
        conn.close()


def balance(db: Path, item_id: int = 1) -> dict:
    data = json.loads(ok(db, "status", "--json"))
    return next(e for e in data["items"] if e["id"] == item_id)["usage"]


# --------------------------------------------------------------------------
# 1. export --output must not overwrite the active ledger
# --------------------------------------------------------------------------


def _assert_intact(db: Path) -> None:
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()
    assert balance(db)["used"] == "10"
    assert len(usage_rows(db)) == 1


@pytest.mark.parametrize("kind", ["absolute", "relative", "dotdot", "symlink", "wal", "shm", "journal",
                                  "symlink-wal", "symlink-parent-wal", "hardlink"])
def test_export_refuses_to_overwrite_active_ledger(ledger, tmp_path, kind):
    before = ledger.read_bytes()
    cwd = tmp_path
    if kind == "absolute":
        target = str(ledger)
    elif kind == "relative":
        target = "ledger.db"
    elif kind == "dotdot":
        (tmp_path / "sub").mkdir()
        target = os.path.join("sub", "..", "ledger.db")
    elif kind == "symlink":
        link = tmp_path / "alias.db"
        link.symlink_to(ledger)
        target = str(link)
    elif kind in ("wal", "shm", "journal"):
        target = "ledger.db-" + kind
    elif kind == "symlink-wal":
        link = tmp_path / "wal-alias"
        link.symlink_to(Path(str(ledger) + "-wal"))  # sidecar need not exist yet
        target = str(link)
    elif kind == "symlink-parent-wal":
        real_dir = tmp_path / "realdir"
        real_dir.mkdir()
        db2 = real_dir / "ledger.db"
        ledger.replace(db2)
        (tmp_path / "dirlink").symlink_to(real_dir)
        ledger = db2
        target = os.path.join("dirlink", "ledger.db-wal")
        before = ledger.read_bytes()
    elif kind == "hardlink":
        link = tmp_path / "hard.db"
        os.link(ledger, link)
        target = str(link)
    wal = Path(str(ledger) + "-wal")
    wal_before = wal.read_bytes() if wal.exists() else None

    proc = cli(ledger, "export", "--output", target, cwd=cwd)
    out, err = text(proc)
    assert proc.returncode != 0, out
    assert "refusing to write export" in err
    assert ledger.read_bytes() == before
    if kind in ("wal", "symlink-wal", "symlink-parent-wal"):
        assert (wal.read_bytes() if wal.exists() else None) == wal_before
    if kind == "shm":
        assert not (tmp_path / "ledger.db-shm").exists() or ledger.parent == tmp_path
    _assert_intact(ledger)


def test_export_to_other_file_still_works(ledger, tmp_path):
    target = tmp_path / "ledger.db.export.json"
    proc = cli(ledger, "export", "--output", str(target))
    assert proc.returncode == 0, text(proc)[1]
    assert json.loads(target.read_text(encoding="utf-8"))["items"]
    _assert_intact(ledger)


def test_export_refuses_before_creating_output_via_env_db(ledger, tmp_path):
    proc = cli(None, "export", "-o", "ledger.db", cwd=tmp_path, env_extra={"QUOTAMORROW_DB": str(ledger)})
    assert proc.returncode != 0
    assert "refusing" in text(proc)[1]
    _assert_intact(ledger)


# --------------------------------------------------------------------------
# 2. cp1252 output (ordinary Windows code page, redirected)
# --------------------------------------------------------------------------

CP1252 = {"PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}


@pytest.mark.parametrize("args", [
    ("--help",), ("-h",), ("usage", "--help"), ("usage", "import", "--help"), ("export", "--help"),
    ("status",), ("status", "--json"), ("check",), ("check", "--json"), ("upcoming", "--days", "30"),
    ("demo",), ("list",), ("usage", "list"),
])
def test_cli_output_under_cp1252(ledger, args):
    proc = cli(ledger, *args, env_extra=CP1252)
    assert proc.returncode in (0, 1), proc.stderr
    assert b"UnicodeEncodeError" not in proc.stderr
    assert b"Traceback" not in proc.stderr
    proc.stdout.decode("cp1252")
    proc.stderr.decode("cp1252")
    if args in (("--help",), ("-h",)):
        assert b"usage: quotamorrow" in proc.stdout


def test_help_without_command_under_cp1252(ledger):
    proc = cli(None, env_extra=CP1252, now=None)
    assert proc.returncode == 0
    assert b"UnicodeEncodeError" not in proc.stderr


def test_non_cp1252_user_text_does_not_crash_under_cp1252(ledger):
    ok(ledger, "add", "credit", "--provider", "Example", "--name", "\u989d\u5ea6".encode().decode("unicode_escape"),
       "--amount", "5", "--unit", "USD")
    for args in (("status",), ("status", "--json"), ("list",), ("export",)):
        proc = cli(ledger, *args, env_extra=CP1252)
        assert proc.returncode == 0, proc.stderr
        assert b"UnicodeEncodeError" not in proc.stderr
        proc.stdout.decode("cp1252")


def test_error_messages_under_cp1252(ledger):
    proc = cli(ledger, "show", "999", env_extra=CP1252)
    assert proc.returncode == 1
    assert b"UnicodeEncodeError" not in proc.stderr


# --------------------------------------------------------------------------
# 3. usage unit validation and legacy mismatched rows
# --------------------------------------------------------------------------


def test_usage_add_rejects_mismatched_unit(ledger):
    proc = cli(ledger, "usage", "add", "--item", "1", "--amount", "90", "--unit", "tokens")
    out, err = text(proc)
    assert proc.returncode != 0
    assert "tokens" in err and "requests" in err
    assert len(usage_rows(ledger)) == 1
    assert balance(ledger)["used"] == "10"
    # Same unit in different case is accepted; omitted unit defaults to the item's unit.
    ok(ledger, "usage", "add", "--item", "1", "--amount", "5", "--unit", "Requests")
    ok(ledger, "usage", "add", "--item", "1", "--amount", "5")
    assert balance(ledger)["used"] == "20"


def test_usage_import_rejects_mismatched_unit(ledger, tmp_path):
    f = tmp_path / "bad-unit.csv"
    f.write_text("item,amount,unit,at,id\n1,5,requests,2026-12-25T18:30:00Z,a1\n1,90,tokens,2026-12-25T18:40:00Z,a2\n",
                 encoding="utf-8")
    for extra in ((), ("--dry-run",)):
        proc = cli(ledger, "usage", "import", str(f), *extra)
        out, err = text(proc)
        assert proc.returncode != 0
        assert "tokens" in err and "requests" in err and "row 3" in err
    assert len(usage_rows(ledger)) == 1
    assert balance(ledger)["used"] == "10"


def _insert_legacy_mismatch(db: Path) -> None:
    conn = sqlite3.connect(db)
    try:
        conn.execute(
            "INSERT INTO usage_records (item_id, amount, unit, occurred_at, source, notes, external_id, dedupe_key, created_at) "
            "VALUES (1, '90', 'tokens', '2026-12-26T02:00:00+00:00', 'manual', NULL, NULL, 'manual:legacy', "
            "'2026-12-26T02:00:00+00:00')"
        )
        conn.commit()
    finally:
        conn.close()


def test_legacy_mismatched_row_warns_in_status_and_check(ledger):
    _insert_legacy_mismatch(ledger)
    assert balance(ledger)["used"] == "10"  # excluded from the balance, as before

    proc = cli(ledger, "status")
    out, err = text(proc)
    assert proc.returncode == 0
    assert "warning" in out.lower() and "tokens" in out and "usage list --item 1" in out

    data = json.loads(ok(ledger, "status", "--json"))
    assert data["warnings"][0]["kind"] == "unit_mismatch"
    assert data["warnings"][0]["records"] == 1 and data["warnings"][0]["item_id"] == 1

    proc = cli(ledger, "check", "--days", "0")
    out, err = text(proc)
    assert proc.returncode == 1
    assert "unit_mismatch" not in out
    assert "tokens" in out and "excluded" in out

    proc = cli(ledger, "check", "--days", "0", "--json")
    out, _ = text(proc)
    assert proc.returncode == 1
    data = json.loads(out)
    assert data["needs_attention"] is True
    alert = next(a for a in data["alerts"] if a["kind"] == "unit_mismatch")
    assert alert["records"] == 1 and alert["record_units"] == ["tokens"]


# --------------------------------------------------------------------------
# 4. import conflicts on external ids
# --------------------------------------------------------------------------


def _csv(path: Path, rows: list[str]) -> Path:
    path.write_text("item,amount,unit,at,id\n" + "".join(r + "\n" for r in rows), encoding="utf-8")
    return path


def test_import_conflict_within_file_rolls_back(ledger, tmp_path):
    f = _csv(tmp_path / "conflict.csv", [
        "1,3,requests,2026-12-25T18:10:00Z,other",
        "1,10,requests,2026-12-25T18:20:00Z,dup",
        "1,30,requests,2026-12-25T18:20:00Z,dup",
    ])
    for extra in ((), ("--dry-run",)):
        proc = cli(ledger, "usage", "import", str(f), *extra)
        out, err = text(proc)
        assert proc.returncode != 0
        assert "conflict" in err and "'dup'" in err and "10" in err and "30" in err
    rows = usage_rows(ledger)
    assert len(rows) == 1 and rows[0][4] is None  # nothing from the file, including 'other'
    assert balance(ledger)["used"] == "10"


def test_import_conflict_against_ledger_and_idempotent_reimport(ledger, tmp_path):
    first = _csv(tmp_path / "first.csv", ["1,10,requests,2026-12-25T18:20:00Z,dup"])
    proc = cli(ledger, "usage", "import", str(first))
    assert proc.returncode == 0, text(proc)[1]
    assert balance(ledger)["used"] == "20"

    changed = _csv(tmp_path / "changed.csv", [
        "1,4,requests,2026-12-25T18:25:00Z,new-one",
        "1,30,requests,2026-12-25T18:20:00Z,dup",
    ])
    for extra in ((), ("--dry-run",)):
        proc = cli(ledger, "usage", "import", str(changed), *extra)
        out, err = text(proc)
        assert proc.returncode != 0
        assert "conflict" in err and "'dup'" in err and "already in the ledger" in err
    rows = usage_rows(ledger)
    assert sorted(r[2] for r in rows if r[4] == "dup") == ["10"]
    assert not any(r[4] == "new-one" for r in rows)
    assert balance(ledger)["used"] == "20"

    for _ in range(2):
        proc = cli(ledger, "usage", "import", str(first))
        out, err = text(proc)
        assert proc.returncode == 0, err
        assert "inserted 0" in out and "skipped 1 duplicate" in out
    assert balance(ledger)["used"] == "20"
    assert len(usage_rows(ledger)) == 2


def test_import_identical_external_id_twice_in_file_is_duplicate(ledger, tmp_path):
    f = _csv(tmp_path / "same.csv", [
        "1,10,requests,2026-12-25T18:20:00Z,dup",
        "1,10.0,requests,2026-12-25T18:20:00Z,dup",
    ])
    proc = cli(ledger, "usage", "import", str(f))
    out, err = text(proc)
    assert proc.returncode == 0, err
    assert "inserted 1" in out and "skipped 1 duplicate" in out


def test_import_json_conflict(ledger, tmp_path):
    f = tmp_path / "c.json"
    f.write_text(json.dumps([
        {"item": 1, "amount": 10, "at": "2026-12-25T18:20:00Z", "id": "j1"},
        {"item": 1, "amount": 30, "at": "2026-12-25T18:20:00Z", "id": "j1"},
    ]), encoding="utf-8")
    proc = cli(ledger, "usage", "import", str(f))
    assert proc.returncode != 0 and "conflict" in text(proc)[1]
    assert len(usage_rows(ledger)) == 1


# --------------------------------------------------------------------------
# 5. check --json always prints valid JSON
# --------------------------------------------------------------------------


def test_check_json_without_alerts_is_valid_json(ledger):
    proc = cli(ledger, "check", "--days", "0", "--json")
    out, err = text(proc)
    assert proc.returncode == 0, err
    data = json.loads(out)
    assert data["needs_attention"] is False
    assert data["alerts"] == []
    assert data["days"] == 0 and data["include_resets"] is False

    ok(ledger, "usage", "add", "--item", "1", "--amount", "100", "--at", "2026-12-25T18:30:00Z")
    proc = cli(ledger, "check", "--days", "0", "--json")
    out, _ = text(proc)
    assert proc.returncode == 1
    data = json.loads(out)
    assert data["needs_attention"] is True and data["alerts"]
    assert set(data) >= {"generated_at", "days", "include_resets", "needs_attention", "alerts"}

    # Text mode keeps printing nothing when quiet.
    proc = cli(ledger, "check", "--days", "0")
    assert proc.returncode == 1  # quota exhausted by the 100 added above


def test_check_json_quiet_text_mode_unchanged(tmp_path):
    db = tmp_path / "quiet.db"
    ok(db, "add", "credit", "--provider", "Example", "--name", "later", "--amount", "5", "--unit", "USD",
       "--expires", "2028-01-01", "--timezone", "UTC")
    proc = cli(db, "check", "--days", "0")
    assert proc.returncode == 0 and proc.stdout == b""
    proc = cli(db, "check", "--days", "0", "--json")
    assert proc.returncode == 0
    data = json.loads(proc.stdout.decode("utf-8"))
    assert data["needs_attention"] is False and data["alerts"] == []


# --------------------------------------------------------------------------
# 6. Chinese + emoji in JSON stdout under legacy encodings
# --------------------------------------------------------------------------

CN_NAME = "中文额度 🚀🎉"
CN_PROVIDER = "提供商-测试 🔥"
CN_NOTE = "备注：测试中文与表情 ✨"
CN_USAGE_NOTE = "用量备注 中文 🧪✅"
LEGACY_ENCODINGS = ("cp1252", "gbk", "ascii", "latin-1")


def _seed_unicode(db: Path, *, expiring: bool) -> None:
    ok(db, "add", "credit", "--provider", CN_PROVIDER, "--name", CN_NAME, "--amount", "10",
       "--unit", "USD", "--expires", "2026-12-27" if expiring else "2030-01-01",
       "--timezone", "UTC", "--notes", CN_NOTE)
    ok(db, "usage", "add", "--item", "1", "--amount", "2", "--at", "2026-12-25T18:00:00Z",
       "--notes", CN_USAGE_NOTE)


def _legacy_json(db: Path, encoding: str, *args: str):
    proc = cli(db, *args, env_extra={"PYTHONUTF8": "0", "PYTHONIOENCODING": encoding})
    assert b"Traceback" not in proc.stderr, proc.stderr
    assert b"UnicodeEncodeError" not in proc.stderr
    raw = proc.stdout
    decoded = raw.decode(encoding)  # must be representable in the legacy encoding
    assert b"\\U000" not in raw and b"\\x" not in raw, raw
    return proc.returncode, json.loads(decoded), raw


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


@pytest.mark.parametrize("encoding", LEGACY_ENCODINGS)
def test_json_stdout_with_chinese_and_emoji_under_legacy_encodings(tmp_path, encoding):
    db = tmp_path / "unicode.db"
    _seed_unicode(db, expiring=True)

    code, data, raw = _legacy_json(db, encoding, "status", "--json")
    assert code == 0
    item = data["items"][0]
    assert (item["name"], item["provider"], item["notes"]) == (CN_NAME, CN_PROVIDER, CN_NOTE)
    assert raw.isascii()  # legacy encodings get pure-ASCII JSON

    code, data, _ = _legacy_json(db, encoding, "upcoming", "--days", "30", "--json")
    assert code == 0
    assert CN_NAME in set(_strings(data)) and CN_PROVIDER in set(_strings(data))

    code, data, _ = _legacy_json(db, encoding, "check", "--days", "7", "--json")
    assert code == 1
    assert data["needs_attention"] is True and data["alerts"]
    messages = " ".join(a["message"] for a in data["alerts"])
    assert CN_NAME in messages and CN_PROVIDER in messages and "🚀🎉" in messages and "🔥" in messages

    code, data, _ = _legacy_json(db, encoding, "usage", "list", "--json")
    assert code == 0
    assert CN_USAGE_NOTE in set(_strings(data))

    code, data, _ = _legacy_json(db, encoding, "list", "--json")
    assert code == 0 and data[0]["name"] == CN_NAME

    code, data, _ = _legacy_json(db, encoding, "show", "1", "--json")
    assert code == 0 and data["notes"] == CN_NOTE and data["provider"] == CN_PROVIDER

    code, data, _ = _legacy_json(db, encoding, "export", "--format", "json")
    assert code == 0
    assert CN_NAME in set(_strings(data)) and CN_NOTE in set(_strings(data))
    assert CN_USAGE_NOTE in set(_strings(data)) or CN_PROVIDER in set(_strings(data))


@pytest.mark.parametrize("encoding", LEGACY_ENCODINGS)
def test_check_json_without_alerts_under_legacy_encodings(tmp_path, encoding):
    db = tmp_path / "quiet-unicode.db"
    _seed_unicode(db, expiring=False)
    code, data, _ = _legacy_json(db, encoding, "check", "--days", "7", "--json")
    assert code == 0
    assert data["needs_attention"] is False and data["alerts"] == []
    # The same ledger still round-trips its Chinese + emoji through status.
    code, status, _ = _legacy_json(db, encoding, "status", "--json")
    assert code == 0 and status["items"][0]["name"] == CN_NAME


def test_json_stdout_under_utf8_keeps_readable_unicode(tmp_path):
    db = tmp_path / "utf8.db"
    _seed_unicode(db, expiring=True)
    for args in (("status", "--json"), ("export", "--format", "json"), ("usage", "list", "--json")):
        proc = cli(db, *args, env_extra={"PYTHONUTF8": "0", "PYTHONIOENCODING": "utf-8"})
        assert proc.returncode == 0, proc.stderr
        out = proc.stdout.decode("utf-8")
        assert CN_NAME in out or CN_USAGE_NOTE in out
        assert "\\u4e2d" not in out
        json.loads(out)


@pytest.mark.parametrize("encoding", LEGACY_ENCODINGS)
def test_export_json_to_file_is_utf8_under_legacy_encodings(tmp_path, encoding):
    db = tmp_path / "file-unicode.db"
    _seed_unicode(db, expiring=True)
    target = tmp_path / "导出 export.json"
    proc = cli(db, "export", "--format", "json", "--output", str(target),
               env_extra={"PYTHONUTF8": "0", "PYTHONIOENCODING": encoding})
    assert proc.returncode == 0, proc.stderr
    text_out = target.read_text(encoding="utf-8")
    assert CN_NAME in text_out and "🚀🎉" in text_out
    data = json.loads(text_out)
    strings = set(_strings(data))
    assert {CN_NAME, CN_PROVIDER, CN_NOTE} <= strings
