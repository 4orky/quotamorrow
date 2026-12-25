# Contributing to QuotaMorrow

Thanks for your interest in QuotaMorrow (额度明日账本). Contributions that solve real
problems and keep the project easy to maintain are welcome.

## Development setup

QuotaMorrow needs Python 3.11 or newer and has no third-party runtime dependencies on
Linux and macOS (Windows installs `tzdata`).

```bash
git clone https://github.com/4orky/quotamorrow.git
cd quotamorrow
python -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
python -m pip install -e ".[dev]"
```

## Running the tests

```bash
python -m pytest -q
```

Please run the suite on each supported Python version (3.11, 3.12 and 3.13) when you can,
for example with [uv](https://docs.astral.sh/uv/):

```bash
for v in 3.11 3.12 3.13; do
  uv run --python "$v" --extra dev python -m pytest -q
done
```

CI runs the same tests on Ubuntu, macOS and Windows for Python 3.11, 3.12 and 3.13,
builds the sdist and wheel, installs the wheel in a clean environment, and runs the
secret-leak check.

## Secret-leak check

Before opening a pull request, run:

```bash
python scripts/check_secrets.py
```

It fails if tracked files contain secret-looking strings (API keys, tokens, private keys)
or ledger database files.

## Pull request expectations

- **Real, reproducible changes.** Each commit should correspond to an actual change, with a
  clear message. Include tests for new behaviour and bug fixes, and make sure the full
  suite passes.
- **No real credentials or real data.** Never commit API keys, tokens, passwords, `.env`
  files or real ledger databases (`*.db`, `*.sqlite*`). Use clearly labelled dummy data in
  tests, examples, screenshots and issue reports.
- **Keep the privacy guarantees.** Do not add network calls, credential storage, or anything
  that sends requests consuming paid quota. Runtime dependencies stay at zero on Linux and
  macOS; discuss any new dependency in an issue first.
- **Update the docs.** If behaviour changes, update `README.md`, `README.zh-CN.md` and
  `CHANGELOG.md`, and keep the "Implemented" and "Planned" lists accurate.
- **Be honest about scope.** Do not claim features, users, stars or benchmarks that do not exist.

## Reporting issues

Open an issue with the QuotaMorrow version (`quotamorrow --version`), your operating system
and Python version, the exact command, and the output. Replace any real provider data with
dummy values before posting.

## License

By contributing, you agree that your contributions are licensed under the [MIT License](LICENSE).
