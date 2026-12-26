# QuotaMorrow

**English** | [简体中文](README.zh-CN.md)

> **Know what's left. Know what's next.**

QuotaMorrow (额度明日账本) is a local-first command-line ledger for developers who
juggle AI API subscriptions, prepaid or granted credits, free-tier quotas and API
key expiry dates. It keeps four questions in one place: what is left, when does it
reset, when does it renew or expire, and am I close to my budget?

- **Local-first.** Everything lives in a single SQLite file in your user data directory.
- **Zero credentials.** QuotaMorrow never asks for, stores or uses API keys. An
  `api_key` item records only a label and an expiry date.
- **Zero network calls.** The CLI has no network code and never contacts any provider.
- **Never consumes paid quota.** Nothing is probed or called on your behalf; usage is
  entered by you or imported from files you export yourself.
- **Zero third-party runtime dependencies** on Linux and macOS (Windows additionally
  installs the official `tzdata` package for IANA time zones).

**Status: v0.1.1 is publicly available on GitHub** (not yet published to PyPI — install from source below).

## Demo

Both screenshots are rendered from the real output of
`quotamorrow --now 2026-12-26T03:00:00+08:00 demo`. **All data shown is built-in dummy
demo data**; provider names are used only as examples.

![QuotaMorrow demo: status overview with usage, remaining quota and monthly budgets (dummy data)](docs/assets/demo-status.png)

*Status overview: overdue items first, current-cycle usage and remaining quota, the next
reset/renewal/expiry in each item's time zone, and monthly budgets. Dummy demo data.*

![QuotaMorrow demo: check alerts, check --include-resets, and idempotent CSV import (dummy data)](docs/assets/demo-check.png)

*Default `check` (routine resets excluded), `check --include-resets`, and the same CSV
imported twice without duplicates. Dummy demo data.*

Try it yourself (uses a temporary ledger and never touches your real one):

```bash
quotamorrow demo
```

## Implemented (v0.1.1)

**Ledger**

- Four item types: `subscription`, `credit` (prepaid or granted), `free_quota`, and
  `api_key` (label and expiry date only).
- CRUD commands: `add`, `list`, `show`, `edit`, `remove`.
- SQLite storage with schema versioning; v1 ledgers are migrated to v2 in place.

**Reset cycles and time zones**

- `daily`, `weekly`, `monthly` (month-end clamping, leap years), `interval`
  (every N hours/days from an anchor) and `rolling` windows (e.g. 5h, 7d).
- IANA time zones per item, with daylight-saving handling.

**Usage and budgets**

- `usage add` and `usage list` (filters `--item`, `--since`, `--until`, `--json`).
- `usage import` for local CSV/JSON files, with column mapping (`--map FIELD=COLUMN`),
  `--dry-run` preview and deterministic deduplication.
- `budget set|list|remove`: an overall monthly budget per currency or a per-item
  monthly budget, with warn (default 80%) and critical (default 100%) thresholds.

**Views, alerts and export**

- `status`: every item with used/left amounts, next event and budget level, plus a budget table.
- `upcoming --days N`: events in the next N days plus overdue one-off events.
- `check [--days N] [--include-resets] [--json]`: prints nothing and exits 0 when nothing
  needs attention; otherwise prints alerts and exits 1, so it can run from cron.
  With `--json`, a JSON document is always printed: `needs_attention: false` with
  `alerts: []` when nothing needs attention.
  Routine free-quota resets are excluded by default; `--include-resets` adds them.
- `export --format json|csv|markdown [--output PATH]`.
- `demo`: a self-contained walkthrough on built-in dummy data.

**Safety**

- A guard rejects text that looks like a secret key (for example `sk-`, `AIza`,
  `ghp_`, `xai-`) in names, labels and notes.
- `scripts/check_secrets.py` scans tracked files for secret-looking strings and ledger databases.

## Planned (Roadmap)

These are **not implemented**. They may change based on real issues and feedback.

- Optional read-only sync from providers' free balance endpoints (never calls that cost money).
- Importing usage from local coding-agent logs.
- A local web dashboard or terminal UI.
- Desktop or push notifications.
- A library of provider free-tier presets.

QuotaMorrow will never send requests that consume paid quota.

## Installation

QuotaMorrow requires Python 3.11 or newer. **It is not published on PyPI yet**, so
install it from a source checkout for now:

```bash
git clone https://github.com/4orky/quotamorrow.git   # available once the repository is published
cd quotamorrow
pipx install .          # or: uv tool install .
# or, inside a virtual environment:
python -m pip install .
```

Without cloning, from a downloaded source archive or checkout directory:

```bash
pipx install /path/to/quotamorrow
```

Once a PyPI release exists, `pipx install quotamorrow`, `uv tool install quotamorrow`
or `pip install quotamorrow` will work. Until then those commands will fail.

Check the installation:

```bash
quotamorrow --version   # quotamorrow 0.1.1
```

## Quickstart

```bash
# See a full walkthrough on dummy data
quotamorrow demo

# Add items
quotamorrow add subscription --provider OpenAI --name "ChatGPT Plus" --price 20 --currency USD \
  --cycle monthly --day 31 --timezone Asia/Shanghai
quotamorrow add credit --provider Anthropic --name "Promo credit" --amount 25 --unit USD \
  --expires 2027-01-15 --timezone Asia/Shanghai
quotamorrow add free-quota --provider Google --name "Gemini free tier" --limit 1500 --unit requests \
  --cycle daily --at 00:00 --timezone America/Los_Angeles
quotamorrow add free-quota --provider Anthropic --name "Rolling window" --limit 50 --unit messages \
  --cycle rolling --window 5h --timezone UTC
quotamorrow add api-key --provider xAI --name "laptop label" --expires 2027-01-10

# Overview and upcoming events
quotamorrow status
quotamorrow upcoming --days 30

# Record usage by hand (item = id, unique name, or provider/name)
quotamorrow usage add --item "Gemini free tier" --amount 120
quotamorrow usage add --item 1 --amount 1 --unit month --cost 20 --currency USD
quotamorrow usage list --item "Gemini free tier"

# Import usage from a local CSV/JSON file (preview first, then import; re-importing is safe)
quotamorrow usage import usage.csv --dry-run
quotamorrow usage import usage.csv
quotamorrow usage import export.json --map item=model --map amount=tokens

# Monthly budgets
quotamorrow budget set --overall --amount 30 --currency USD
quotamorrow budget set --item "Gemini free tier" --amount 5 --currency USD --warn 80 --critical 100
quotamorrow budget list

# Alerts (exit code 1 when something needs attention)
quotamorrow check --days 7
quotamorrow check --days 7 --include-resets

# Export
quotamorrow export --format markdown --output ledger.md
quotamorrow export --format csv
quotamorrow export --format json
```

A CSV import file can use these columns (aliases are recognised, or map them with `--map`):

```csv
item,amount,unit,at,cost,currency,notes
Gemini free tier,40,requests,2026-12-25T11:00,0.10,USD,example
```

Run `check` from cron every morning and mail the output only when something needs attention:

```cron
0 9 * * * quotamorrow check --days 7
```

`check` exit codes: `0` nothing needs attention, `1` alerts found (or invalid input such as
a negative `--days`).

## Where data is stored

The ledger is a SQLite file. `--db PATH` or the `QUOTAMORROW_DB` environment variable
override the location. Defaults:

| Platform | Default path |
|---|---|
| Linux / BSD | `${XDG_DATA_HOME:-~/.local/share}/quotamorrow/ledger.db` |
| macOS | `~/Library/Application Support/quotamorrow/ledger.db` |
| Windows | `%LOCALAPPDATA%\quotamorrow\ledger.db` |

## Privacy & Security

- **Offline by default.** The package contains no network client code and makes no requests.
- **No credentials.** There is no field for API keys, tokens or passwords. The secret-pattern
  guard rejects common key formats pasted into text fields; it is a safety net against
  accidents, not a complete secret scanner.
- **Your data stays with you.** The database lives in your user data directory, outside any
  repository. The project's `.gitignore` excludes `*.db`, `*.sqlite*` and `.env` files.
- **No automatic spending.** Usage is only what you record or import; nothing calls a paid API.
- **Isolated demo.** `quotamorrow demo` works on a temporary ledger with dummy data.

## Development

```bash
git clone https://github.com/4orky/quotamorrow.git
cd quotamorrow
python -m pip install -e ".[dev]"
python -m pytest
python scripts/check_secrets.py
```

See [CONTRIBUTING.md](CONTRIBUTING.md) and [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE) © 2026 4orky / QuotaMorrow Contributors
