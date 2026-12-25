"""Built-in demonstration with dummy data.

`quotamorrow demo` builds a throw-away ledger in a temporary directory, fills it
with clearly labelled dummy items, usage and budgets, and prints `status`,
`upcoming`, `check` (default and with `--include-resets`), a Markdown export and an idempotent import check. The
user's real ledger is never opened.
"""

from __future__ import annotations

import io
import tempfile
from pathlib import Path

DEMO_NOW = "2026-12-26T03:00:00+08:00"

# (argv) commands that create dummy data. Dates are relative to DEMO_NOW's month.
SEED_COMMANDS: list[list[str]] = [
    ["add", "subscription", "--provider", "OpenAI", "--name", "ChatGPT Plus (demo)", "--price", "20",
     "--currency", "USD", "--cycle", "monthly", "--day", "31", "--timezone", "Asia/Shanghai"],
    ["add", "subscription", "--provider", "ExampleCloud", "--name", "Annual plan (demo)", "--price", "96",
     "--currency", "USD", "--next-due", "2027-01-15", "--auto-renew", "no", "--timezone", "UTC"],
    ["add", "credit", "--provider", "Anthropic", "--name", "Promo credit (demo)", "--amount", "25",
     "--unit", "USD", "--expires", "2027-01-15", "--timezone", "Asia/Shanghai"],
    ["add", "credit", "--provider", "ExampleAI", "--name", "Expired grant (demo)", "--amount", "5",
     "--unit", "USD", "--expires", "2026-12-20", "--timezone", "UTC"],
    ["add", "free-quota", "--provider", "Google", "--name", "Gemini free tier (demo)", "--limit", "1500",
     "--unit", "requests", "--cycle", "daily", "--at", "00:00", "--timezone", "America/Los_Angeles"],
    ["add", "free-quota", "--provider", "Mistral", "--name", "Weekly quota (demo)", "--limit", "100",
     "--unit", "requests", "--cycle", "weekly", "--weekday", "mon", "--timezone", "Europe/Paris"],
    ["add", "free-quota", "--provider", "Anthropic", "--name", "Rolling window (demo)", "--limit", "50",
     "--unit", "messages", "--cycle", "rolling", "--window", "5h", "--timezone", "UTC"],
    ["add", "free-quota", "--provider", "ExampleAI", "--name", "Every 12h (demo)", "--limit", "200",
     "--unit", "requests", "--cycle", "interval", "--every", "12h", "--anchor", "2026-12-01T00:00Z",
     "--timezone", "UTC"],
    ["add", "api-key", "--provider", "xAI", "--name", "laptop label (demo)", "--expires", "2027-01-10",
     "--timezone", "Asia/Shanghai"],
    # usage (dummy)
    ["usage", "add", "--item", "5", "--amount", "1230", "--at", "2026-12-25T10:00", "--notes", "demo"],
    ["usage", "add", "--item", "6", "--amount", "45", "--at", "2026-12-24T09:00", "--notes", "demo"],
    ["usage", "add", "--item", "7", "--amount", "12", "--at", "2026-12-25T16:30Z", "--notes", "demo"],
    ["usage", "add", "--item", "7", "--amount", "18", "--at", "2026-12-25T18:10Z", "--notes", "demo"],
    ["usage", "add", "--item", "7", "--amount", "9", "--at", "2026-12-25T12:00Z", "--notes", "demo (already rolled off)"],
    ["usage", "add", "--item", "3", "--amount", "21.5", "--unit", "USD", "--at", "2026-12-10T12:00", "--notes", "demo"],
    ["usage", "add", "--item", "1", "--amount", "1", "--unit", "month", "--cost", "20", "--currency", "USD",
     "--at", "2026-12-01T00:00", "--notes", "demo subscription charge"],
    ["usage", "add", "--item", "8", "--amount", "60", "--cost", "3.40", "--currency", "USD",
     "--at", "2026-12-25T13:00Z", "--notes", "demo"],
    # budgets (dummy)
    ["budget", "set", "--overall", "--amount", "30", "--currency", "USD"],
    ["budget", "set", "--item", "8", "--amount", "4", "--currency", "USD", "--warn", "80"],
]

DEMO_CSV = """item,amount,unit,at,cost,currency,notes
5,40,requests,2026-12-25T11:00,0.10,USD,demo import
6,10,requests,2026-12-25T08:00,,,demo import
"""


def run_demo(now_text: str | None, out, err) -> int:
    from quotamorrow.cli import main

    now = now_text or DEMO_NOW
    with tempfile.TemporaryDirectory(prefix="quotamorrow-demo-") as tmp:
        db_path = str(Path(tmp) / "demo-ledger.db")

        def run(*args: str) -> tuple[int, str, str]:
            o, e = io.StringIO(), io.StringIO()
            code = main(["--db", db_path, "--now", now, *args], stdout=o, stderr=e, stdin=io.StringIO())
            return code, o.getvalue(), e.getvalue()

        for cmd in SEED_COMMANDS:
            code, _, e = run(*cmd)
            if code != 0:
                print(f"demo setup failed: {' '.join(cmd)}: {e.strip()}", file=err)
                return 1

        print("QuotaMorrow demo (dummy data in a temporary ledger; your real ledger is not touched)", file=out)
        print(f"Fixed clock: {now}\n", file=out)

        sections = [
            ("status", ["status"]),
            ("upcoming --days 30", ["upcoming", "--days", "30"]),
            ("check --days 7", ["check", "--days", "7"]),
            ("check --days 7 --include-resets", ["check", "--days", "7", "--include-resets"]),
            ("export --format markdown", ["export", "--format", "markdown"]),
        ]
        for title, args in sections:
            code, o, e = run(*args)
            print(f"$ quotamorrow {title}", file=out)
            print(o.rstrip("\n"), file=out)
            if args[0] == "check":
                print(f"(exit code {code})", file=out)
            if e:
                print(e.rstrip("\n"), file=err)
            print(file=out)

        csv_path = Path(tmp) / "demo-usage.csv"
        csv_path.write_text(DEMO_CSV, encoding="utf-8")
        print("$ quotamorrow usage import demo-usage.csv   (twice, to show idempotent deduplication)", file=out)
        for attempt in (1, 2):
            code, o, e = run("usage", "import", str(csv_path))
            print(f"  import #{attempt}: {o.strip()}", file=out)
            if e:
                print(e.rstrip("\n"), file=err)
        code, o, _ = run("usage", "list", "--json")
        import json

        print(f"  usage records after both imports: {len(json.loads(o))}", file=out)
    return 0
