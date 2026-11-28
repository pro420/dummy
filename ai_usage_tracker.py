#!/usr/bin/env python3
"""Daily AI usage tracker.

A small command-line tool (standard library only) that records how you use AI
tools each day: which tool/model, how many prompts, tokens, minutes and cost.
Data is stored in a local SQLite database.

Examples:
    python ai_usage_tracker.py log claude --model opus --prompts 12 --minutes 45 --cost 1.20
    python ai_usage_tracker.py log chatgpt --input-tokens 3000 --output-tokens 1500 --note "email drafts"
    python ai_usage_tracker.py today
    python ai_usage_tracker.py list --days 7
    python ai_usage_tracker.py summary --days 30 --by tool
    python ai_usage_tracker.py budget --daily-cost 5 --daily-minutes 120
    python ai_usage_tracker.py export usage.csv
    python ai_usage_tracker.py delete 3

The database defaults to ~/.ai_usage.db; override with --db or AI_USAGE_DB.
"""

from __future__ import annotations

import argparse
import csv
import os
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

DEFAULT_DB = Path(os.environ.get("AI_USAGE_DB", Path.home() / ".ai_usage.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS usage (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    day           TEXT    NOT NULL,             -- YYYY-MM-DD
    logged_at     TEXT    NOT NULL,             -- ISO timestamp
    tool          TEXT    NOT NULL,
    model         TEXT    NOT NULL DEFAULT '',
    prompts       INTEGER NOT NULL DEFAULT 0,
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    minutes       REAL    NOT NULL DEFAULT 0,
    cost          REAL    NOT NULL DEFAULT 0,
    note          TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_usage_day ON usage(day);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

COLUMNS = ["id", "day", "tool", "model", "prompts", "input_tokens",
           "output_tokens", "minutes", "cost", "note"]


# --------------------------------------------------------------------------- #
# Storage
# --------------------------------------------------------------------------- #
class UsageStore:
    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def add(self, *, day: str, tool: str, model: str = "", prompts: int = 0,
            input_tokens: int = 0, output_tokens: int = 0, minutes: float = 0,
            cost: float = 0, note: str = "") -> int:
        cur = self.conn.execute(
            """INSERT INTO usage (day, logged_at, tool, model, prompts,
                   input_tokens, output_tokens, minutes, cost, note)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (day, datetime.now().isoformat(timespec="seconds"), tool.strip().lower(),
             model.strip(), prompts, input_tokens, output_tokens, minutes, cost, note),
        )
        self.conn.commit()
        return cur.lastrowid

    def delete(self, entry_id: int) -> bool:
        cur = self.conn.execute("DELETE FROM usage WHERE id = ?", (entry_id,))
        self.conn.commit()
        return cur.rowcount > 0

    def entries(self, start: str, end: str, tool: str | None = None) -> list[sqlite3.Row]:
        sql = "SELECT * FROM usage WHERE day BETWEEN ? AND ?"
        params: list = [start, end]
        if tool:
            sql += " AND tool = ?"
            params.append(tool.lower())
        sql += " ORDER BY day, id"
        return self.conn.execute(sql, params).fetchall()

    def summary(self, start: str, end: str, group_by: str) -> list[sqlite3.Row]:
        if group_by not in {"day", "tool", "model"}:
            raise ValueError(f"cannot group by {group_by!r}")
        return self.conn.execute(
            f"""SELECT {group_by} AS key,
                       COUNT(*)           AS sessions,
                       SUM(prompts)       AS prompts,
                       SUM(input_tokens)  AS input_tokens,
                       SUM(output_tokens) AS output_tokens,
                       SUM(minutes)       AS minutes,
                       SUM(cost)          AS cost
                FROM usage WHERE day BETWEEN ? AND ?
                GROUP BY {group_by} ORDER BY {group_by}""",
            (start, end),
        ).fetchall()

    def totals(self, start: str, end: str) -> sqlite3.Row:
        return self.conn.execute(
            """SELECT COUNT(*) AS sessions,
                      COALESCE(SUM(prompts), 0)       AS prompts,
                      COALESCE(SUM(input_tokens), 0)  AS input_tokens,
                      COALESCE(SUM(output_tokens), 0) AS output_tokens,
                      COALESCE(SUM(minutes), 0)       AS minutes,
                      COALESCE(SUM(cost), 0)          AS cost
               FROM usage WHERE day BETWEEN ? AND ?""",
            (start, end),
        ).fetchone()

    def get_setting(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_setting(self, key: str, value: str | None) -> None:
        if value is None:
            self.conn.execute("DELETE FROM settings WHERE key = ?", (key,))
        else:
            self.conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
        self.conn.commit()

    def streak(self, today: date) -> int:
        """Number of consecutive days (ending today or yesterday) with usage."""
        days = {r["day"] for r in self.conn.execute("SELECT DISTINCT day FROM usage")}
        cursor = today if today.isoformat() in days else today - timedelta(days=1)
        count = 0
        while cursor.isoformat() in days:
            count += 1
            cursor -= timedelta(days=1)
        return count


# --------------------------------------------------------------------------- #
# Formatting helpers
# --------------------------------------------------------------------------- #
def parse_day(value: str) -> str:
    v = value.strip().lower()
    if v == "today":
        return date.today().isoformat()
    if v == "yesterday":
        return (date.today() - timedelta(days=1)).isoformat()
    try:
        return date.fromisoformat(v).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid date {value!r}; use YYYY-MM-DD, today or yesterday")


def non_negative(kind):
    def convert(value: str):
        n = kind(value)
        if n < 0:
            raise argparse.ArgumentTypeError("must be >= 0")
        return n
    return convert


def fmt_num(n) -> str:
    n = n or 0
    if isinstance(n, float) and not n.is_integer():
        return f"{n:,.1f}"
    return f"{int(n):,}"


def fmt_cost(c) -> str:
    return f"${(c or 0):,.2f}"


def print_table(headers: list[str], rows: list[list[str]]) -> None:
    if not rows:
        print("(no entries)")
        return
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
    line = "  ".join(h.ljust(w) for h, w in zip(headers, widths))
    print(line)
    print("  ".join("-" * w for w in widths))
    for r in rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)))


def bar(value: float, maximum: float, width: int = 24) -> str:
    if maximum <= 0:
        return ""
    filled = int(round(width * min(value / maximum, 1.0)))
    return "#" * filled + "." * (width - filled)


def date_range(days: int, end: str | None = None) -> tuple[str, str]:
    end_d = date.fromisoformat(end) if end else date.today()
    start_d = end_d - timedelta(days=max(days, 1) - 1)
    return start_d.isoformat(), end_d.isoformat()


def print_totals(t: sqlite3.Row, label: str) -> None:
    print(f"{label}: {t['sessions']} sessions | {fmt_num(t['prompts'])} prompts | "
          f"{fmt_num(t['input_tokens'] + t['output_tokens'])} tokens | "
          f"{fmt_num(t['minutes'])} min | {fmt_cost(t['cost'])}")


def budget_warnings(store: UsageStore, day: str) -> list[str]:
    t = store.totals(day, day)
    warnings = []
    for key, field, fmt in (("daily_cost", "cost", fmt_cost),
                            ("daily_minutes", "minutes", lambda v: f"{fmt_num(v)} min"),
                            ("daily_prompts", "prompts", lambda v: f"{fmt_num(v)} prompts")):
        limit = store.get_setting(key)
        if limit is None:
            continue
        limit_v = float(limit)
        used = t[field]
        pct = (used / limit_v * 100) if limit_v else 0
        status = "OVER LIMIT" if used > limit_v else ("near limit" if pct >= 80 else "ok")
        warnings.append(f"  {field:<8} {fmt(used):>14} / {fmt(limit_v):<14} "
                        f"[{bar(used, limit_v, 20)}] {pct:5.1f}%  {status}")
    return warnings


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def cmd_log(store: UsageStore, args) -> None:
    entry_id = store.add(day=args.date, tool=args.tool, model=args.model or "",
                         prompts=args.prompts, input_tokens=args.input_tokens,
                         output_tokens=args.output_tokens, minutes=args.minutes,
                         cost=args.cost, note=args.note or "")
    print(f"Logged entry #{entry_id} for {args.tool.lower()} on {args.date}.")
    warnings = budget_warnings(store, args.date)
    if any("OVER LIMIT" in w or "near limit" in w for w in warnings):
        print("Budget check:")
        print("\n".join(warnings))


def entry_rows(entries) -> list[list[str]]:
    return [[str(e["id"]), e["day"], e["tool"], e["model"], fmt_num(e["prompts"]),
             fmt_num(e["input_tokens"] + e["output_tokens"]), fmt_num(e["minutes"]),
             fmt_cost(e["cost"]), e["note"]] for e in entries]


ENTRY_HEADERS = ["ID", "Date", "Tool", "Model", "Prompts", "Tokens", "Min", "Cost", "Note"]


def cmd_today(store: UsageStore, args) -> None:
    day = args.date
    print(f"AI usage for {day}\n")
    print_table(ENTRY_HEADERS, entry_rows(store.entries(day, day)))
    print()
    print_totals(store.totals(day, day), "Total")
    warnings = budget_warnings(store, day)
    if warnings:
        print("\nBudget:")
        print("\n".join(warnings))
    streak = store.streak(date.today())
    if streak:
        print(f"\nCurrent streak: {streak} day{'s' if streak != 1 else ''} with logged AI usage")


def cmd_list(store: UsageStore, args) -> None:
    start, end = date_range(args.days, args.end)
    print(f"Entries {start} -> {end}\n")
    print_table(ENTRY_HEADERS, entry_rows(store.entries(start, end, args.tool)))


def cmd_summary(store: UsageStore, args) -> None:
    start, end = date_range(args.days, args.end)
    rows = store.summary(start, end, args.by)
    print(f"Summary by {args.by}, {start} -> {end}\n")
    metric = args.metric
    peak = max((r[metric] or 0 for r in rows), default=0)
    table = [[r["key"] or "(none)", str(r["sessions"]), fmt_num(r["prompts"]),
              fmt_num(r["input_tokens"] + r["output_tokens"]), fmt_num(r["minutes"]),
              fmt_cost(r["cost"]), bar(r[metric] or 0, peak)] for r in rows]
    print_table([args.by.capitalize(), "Sessions", "Prompts", "Tokens", "Min", "Cost",
                 f"{metric}"], table)
    print()
    totals = store.totals(start, end)
    print_totals(totals, "Total")
    active_days = len({e["day"] for e in store.entries(start, end)})
    if active_days:
        print(f"Active days: {active_days}/{args.days} | "
              f"avg per active day: {fmt_num(totals['minutes'] / active_days)} min, "
              f"{fmt_cost(totals['cost'] / active_days)}")


def cmd_budget(store: UsageStore, args) -> None:
    changed = False
    for key in ("daily_cost", "daily_minutes", "daily_prompts"):
        value = getattr(args, key)
        if value is not None:
            store.set_setting(key, None if value < 0 else str(value))
            changed = True
    if changed:
        print("Budget updated.")
    limits = {k: store.get_setting(k) for k in ("daily_cost", "daily_minutes", "daily_prompts")}
    if not any(limits.values()):
        print("No daily limits set. Example: budget --daily-cost 5 --daily-minutes 120")
        return
    print("Daily limits:")
    for k, v in limits.items():
        if v is not None:
            print(f"  {k}: {v}")
    print(f"\nToday ({date.today().isoformat()}):")
    print("\n".join(budget_warnings(store, date.today().isoformat())))


def cmd_export(store: UsageStore, args) -> None:
    start, end = date_range(args.days, args.end) if args.days else ("0000-01-01", "9999-12-31")
    entries = store.entries(start, end)
    out = sys.stdout if args.file == "-" else open(args.file, "w", newline="", encoding="utf-8")
    try:
        writer = csv.writer(out)
        writer.writerow(COLUMNS)
        for e in entries:
            writer.writerow([e[c] for c in COLUMNS])
    finally:
        if out is not sys.stdout:
            out.close()
            print(f"Exported {len(entries)} entries to {args.file}")


def cmd_import(store: UsageStore, args) -> None:
    count = 0
    with open(args.file, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            store.add(day=parse_day(row["day"]), tool=row["tool"], model=row.get("model", ""),
                      prompts=int(row.get("prompts") or 0),
                      input_tokens=int(row.get("input_tokens") or 0),
                      output_tokens=int(row.get("output_tokens") or 0),
                      minutes=float(row.get("minutes") or 0),
                      cost=float(row.get("cost") or 0), note=row.get("note", ""))
            count += 1
    print(f"Imported {count} entries from {args.file}")


def cmd_delete(store: UsageStore, args) -> None:
    if store.delete(args.id):
        print(f"Deleted entry #{args.id}.")
    else:
        print(f"No entry with id {args.id}.", file=sys.stderr)
        sys.exit(1)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Track your daily AI usage.")
    p.add_argument("--db", type=Path, default=DEFAULT_DB,
                   help=f"SQLite database path (default: {DEFAULT_DB})")
    sub = p.add_subparsers(dest="command", required=True)

    log = sub.add_parser("log", help="record a usage session")
    log.add_argument("tool", help="AI tool, e.g. claude, chatgpt, copilot")
    log.add_argument("--model", help="model name")
    log.add_argument("--prompts", type=non_negative(int), default=0)
    log.add_argument("--input-tokens", type=non_negative(int), default=0)
    log.add_argument("--output-tokens", type=non_negative(int), default=0)
    log.add_argument("--minutes", type=non_negative(float), default=0)
    log.add_argument("--cost", type=non_negative(float), default=0, help="cost in dollars")
    log.add_argument("--note", help="what you used it for")
    log.add_argument("--date", type=parse_day, default=date.today().isoformat(),
                     help="YYYY-MM-DD, today or yesterday (default: today)")
    log.set_defaults(func=cmd_log)

    today = sub.add_parser("today", help="show a day's usage (default: today)")
    today.add_argument("--date", type=parse_day, default=date.today().isoformat())
    today.set_defaults(func=cmd_today)

    lst = sub.add_parser("list", help="list entries over recent days")
    lst.add_argument("--days", type=int, default=7)
    lst.add_argument("--end", type=parse_day, help="last day of the range (default: today)")
    lst.add_argument("--tool", help="only this tool")
    lst.set_defaults(func=cmd_list)

    summ = sub.add_parser("summary", help="aggregate usage over recent days")
    summ.add_argument("--days", type=int, default=7)
    summ.add_argument("--end", type=parse_day)
    summ.add_argument("--by", choices=["day", "tool", "model"], default="day")
    summ.add_argument("--metric", choices=["minutes", "cost", "prompts", "sessions"],
                      default="minutes", help="metric drawn as a bar")
    summ.set_defaults(func=cmd_summary)

    bud = sub.add_parser("budget", help="set or show daily limits (pass -1 to clear one)")
    bud.add_argument("--daily-cost", type=float)
    bud.add_argument("--daily-minutes", type=float)
    bud.add_argument("--daily-prompts", type=float)
    bud.set_defaults(func=cmd_budget)

    exp = sub.add_parser("export", help="export entries to CSV ('-' for stdout)")
    exp.add_argument("file")
    exp.add_argument("--days", type=int, help="only the last N days")
    exp.add_argument("--end", type=parse_day)
    exp.set_defaults(func=cmd_export)

    imp = sub.add_parser("import", help="import entries from a CSV made by export")
    imp.add_argument("file")
    imp.set_defaults(func=cmd_import)

    dele = sub.add_parser("delete", help="delete an entry by id")
    dele.add_argument("id", type=int)
    dele.set_defaults(func=cmd_delete)
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    store = UsageStore(args.db.expanduser())
    try:
        args.func(store, args)
    finally:
        store.close()


if __name__ == "__main__":
    main()
