#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from kalshi_bot.config import settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Summarize recent observe near-miss candidates.")
    parser.add_argument("--limit", type=int, default=500, help="Max recent rows to load")
    parser.add_argument("--top", type=int, default=8, help="Rows to show per section")
    parser.add_argument("--minutes", type=int, default=240, help="Rolling window in minutes")
    return parser


def load_rows(path: Path, limit: int) -> list[dict]:
    if not path.exists():
        return []
    rows: list[dict] = []
    try:
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return rows[-limit:]


def parse_dt(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def filter_recent(rows: list[dict], minutes: int) -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    return [
        row for row in rows
        if (ts := parse_dt(str(row.get("recorded_at") or ""))) is not None and ts >= cutoff
    ]


def near_miss_rows(rows: list[dict]) -> list[dict]:
    misses: list[dict] = []
    for row in rows:
        for miss in row.get("near_misses") or []:
            if isinstance(miss, dict):
                misses.append(miss)
    return misses


def format_miss(row: dict) -> str:
    return (
        f"{row.get('ticker','')} reason={row.get('reason','unknown')} "
        f"ref={float(row.get('reference_price', 0.0) or 0.0):.3f} "
        f"ask={float(row.get('yes_ask', 0.0) or 0.0):.3f} "
        f"spread={float(row.get('spread', 0.0) or 0.0):.3f} "
        f"vol={float(row.get('volume', 0.0) or 0.0):.0f}"
    )


def best_misses(rows: list[dict], top: int) -> list[str]:
    ranked = sorted(
        rows,
        key=lambda row: (
            -float(row.get("yes_ask", 99.0) or 99.0),
            float(row.get("spread", 99.0) or 99.0),
        ),
    )
    ranked = sorted(
        rows,
        key=lambda row: (
            float(row.get("yes_ask", 99.0) or 99.0),
            float(row.get("spread", 99.0) or 99.0),
            -float(row.get("volume", 0.0) or 0.0),
        ),
    )
    return [format_miss(row) for row in ranked[: max(1, top)]]


def recurring_misses(rows: list[dict], top: int) -> list[str]:
    counter: Counter[str] = Counter()
    latest: dict[str, dict] = {}
    for row in rows:
        ticker = str(row.get("ticker") or "")
        if not ticker:
            continue
        counter[ticker] += 1
        latest[ticker] = row
    return [
        f"{format_miss(latest[ticker])} appearances={count}"
        for ticker, count in counter.most_common(max(1, top))
    ]


def reason_counts(rows: list[dict], top: int) -> list[str]:
    counter: Counter[str] = Counter(str(row.get("reason") or "unknown") for row in rows)
    return [f"{reason}={count}" for reason, count in counter.most_common(max(1, top))]


def print_section(title: str, rows: list[str]) -> None:
    print(title)
    if not rows:
        print("  none")
        return
    for row in rows:
        print(f"  {row}")


def main() -> int:
    args = build_parser().parse_args()
    rows = load_rows(settings.observe_near_miss_log_file, args.limit)
    if not rows:
        print(f"No observe near-miss data found in {settings.observe_near_miss_log_file}")
        return 1

    recent = filter_recent(rows, args.minutes)
    misses = near_miss_rows(recent)

    print("Observe near-miss report")
    print(f"Source: {settings.observe_near_miss_log_file}")
    print(f"Window: last {args.minutes}m")
    print(f"Rows: {len(recent)}")
    print(f"Near misses: {len(misses)}")
    print()
    print_section("Best near misses", best_misses(misses, args.top))
    print()
    print_section("Recurring near misses", recurring_misses(misses, args.top))
    print()
    print_section("Reason counts", reason_counts(misses, args.top))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
