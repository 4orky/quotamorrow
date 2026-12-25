# QuotaMorrow (额度明日账本)

> Know what's left. Know what's next.
> 知道还剩多少，也知道下一次何时重置。

QuotaMorrow is a local-first command-line ledger for developers who juggle AI API
subscriptions, prepaid or granted credits, free-tier quotas and API key expiry
dates. Everything is stored in a local SQLite file. It makes no network
requests and never stores API keys or other secrets.

**Status: pre-alpha, milestone M2 (usage, budgets, alerts, export, demo).** Not published anywhere yet.

## Implemented in M1

- Four item types: `subscription`, `credit`, `free_quota`, `api_key` (label and expiry only).
- SQLite storage with schema versioning (`PRAGMA user_version`).
- CRUD: `add`, `list`, `show`, `edit`, `remove`.
- Reset-cycle engine: `daily`, `weekly`, `monthly` (month-end clamping, leap years),
  `interval` (every N hours/days from an anchor) and `rolling` windows, with IANA
  time zones and DST handling.
- `status` overview and `upcoming --days N`, both with `--json`.
- A guard that rejects text that looks like a secret key.

## Implemented in M2

- Schema v2 migration adding `usage_records` and `budgets` (existing v1 ledgers are upgraded in place).
- `usage add`, `usage list` (filters `--item`, `--since`, `--until`, `--json`).
- `usage import <file>` for CSV and JSON, with `--map FIELD=COLUMN` or `--<field>-column`,
  `--dry-run` preview, and deterministic deduplication (re-importing the same file inserts nothing).
- `budget set|list|remove` for an overall monthly budget per currency or a per-item monthly budget,
  with warn (default 80%) and critical (default 100%) thresholds.
- `status` now shows current-cycle usage, remaining quota/credit, the next rolling-window
  roll-off and per-item budget level, plus a budget table.
- `check [--days N]` (default 7): prints nothing and exits 0 when nothing needs attention;
  otherwise prints alerts and exits 1.
- `export --format json|csv|markdown [--output PATH]`.
- `demo`: a self-contained demonstration on built-in dummy data in a temporary ledger.
- Windows: `tzdata` is installed automatically so IANA time zones work.

## Planned (not implemented yet)

- Bilingual README, screenshots, license and contribution guide (M3).
- Optional read-only balance sync, local agent log import, local UI, notifications (later).

## Development

```bash
python -m pip install -e ".[dev]"
python -m pytest
quotamorrow --help
```
