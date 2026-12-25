# QuotaMorrow (额度明日账本)

> Know what's left. Know what's next.
> 知道还剩多少，也知道下一次何时重置。

QuotaMorrow is a local-first command-line ledger for developers who juggle AI API
subscriptions, prepaid or granted credits, free-tier quotas and API key expiry
dates. Everything is stored in a local SQLite file. It makes no network
requests and never stores API keys or other secrets.

**Status: pre-alpha, milestone M1 (core ledger).** Not published anywhere yet.

## Implemented in M1

- Four item types: `subscription`, `credit`, `free_quota`, `api_key` (label and expiry only).
- SQLite storage with schema versioning (`PRAGMA user_version`).
- CRUD: `add`, `list`, `show`, `edit`, `remove`.
- Reset-cycle engine: `daily`, `weekly`, `monthly` (month-end clamping, leap years),
  `interval` (every N hours/days from an anchor) and `rolling` windows, with IANA
  time zones and DST handling.
- `status` overview and `upcoming --days N`, both with `--json`.
- A guard that rejects text that looks like a secret key.

## Planned (not implemented yet)

- Usage recording and CSV/JSON import (M2).
- Budgets and threshold alerts, `check` exit codes, export, `demo` data (M2).
- Bilingual README, screenshots, contribution guide (M3).

## Development

```bash
python -m pip install -e ".[dev]"
python -m pytest
quotamorrow --help
```
