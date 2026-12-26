# Changelog

All notable changes to QuotaMorrow are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.1] - 2026-12-26

Fixes from the independent review of `2bf0546`.

### Fixed

- `export --output` refuses to overwrite the active ledger database or its SQLite
  `-wal`, `-shm` and `-journal` files, including through relative paths, `..`,
  symbolic links and hard links.
- `--help` and other CLI output no longer crash with `UnicodeEncodeError` when
  stdout/stderr use a legacy encoding such as Windows cp1252.
- `usage add` and `usage import` reject a usage unit that differs from the item's
  unit. Usage rows already stored with a different unit are reported as warnings
  by `status` (text and `--json`) and as `unit_mismatch` alerts by `check`.
- `usage import` reports a conflict (exit 1, nothing written) when the same
  external id appears with different content, either within one file or against
  a record already in the ledger. Identical records are still deduplicated.
- `check --json` prints a JSON document with `needs_attention: false` and
  `alerts: []` when nothing needs attention (it previously printed nothing).
- JSON written to stdout (every `--json` command and `export --format json`
  without `--output`) stays valid JSON when stdout uses a legacy encoding such
  as cp1252, gbk, ascii or latin-1. Non-ASCII text such as Chinese and emoji is
  written with JSON `\uXXXX` escapes, including UTF-16 surrogate pairs for emoji,
  instead of escapes that JSON parsers reject. UTF-8 stdout keeps readable
  Unicode, and files written by `export --output` stay UTF-8.

## [0.1.0] - 2026-12-26

First release candidate, prepared locally and not yet published.

### Added

- Ledger with four item types: `subscription`, `credit`, `free_quota` and `api_key`
  (label and expiry date only; API keys are never stored).
- CRUD commands: `add`, `list`, `show`, `edit`, `remove`.
- SQLite storage with schema versioning and an in-place migration from schema v1 to v2.
- Reset-cycle engine: `daily`, `weekly`, `monthly` (month-end clamping, leap years),
  `interval` and `rolling` windows, with per-item IANA time zones and DST handling.
- `status` overview and `upcoming --days N`, both with `--json`.
- Usage tracking: `usage add`, `usage list`, and `usage import` for local CSV/JSON files
  with column mapping, `--dry-run` preview and deterministic deduplication.
- Monthly budgets: `budget set|list|remove` for overall (per currency) and per-item budgets,
  with configurable warn and critical thresholds.
- `check [--days N] [--json]` with exit code 1 when something needs attention.
- `export --format json|csv|markdown [--output PATH]`.
- `demo`: a self-contained demonstration on built-in dummy data in a temporary ledger.
- Secret-pattern guard for text fields, and `scripts/check_secrets.py` for tracked files.
- Cross-platform GitHub Actions CI (Ubuntu, macOS, Windows; Python 3.11, 3.12, 3.13).
- `tzdata` dependency on Windows only, so IANA time zones work there.
- Bilingual documentation (`README.md`, `README.zh-CN.md`), demo screenshots made from real
  `demo` output with dummy data, MIT `LICENSE`, `CONTRIBUTING.md` and this changelog.

### Changed

- `check` no longer reports routine upcoming free-quota resets by default, so daily resets do
  not make scheduled runs exit 1. Use `check --include-resets` to include them. Overdue items,
  upcoming renewals, ends and expiries, near-limit or exhausted quotas and credits, and budget
  warnings are still reported by default.

[Unreleased]: https://github.com/4orky/quotamorrow/compare/v0.1.1...HEAD
[0.1.1]: https://github.com/4orky/quotamorrow/releases/tag/v0.1.1
[0.1.0]: https://github.com/4orky/quotamorrow/releases/tag/v0.1.0
