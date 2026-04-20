#!/usr/bin/env python3
from __future__ import annotations

import argparse
from collections import Counter

from kalshi_bot.signal_journal import load_recent_signal_entries


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Inspect recent signal journal activity")
    parser.add_argument("--limit", type=int, default=50, help="Number of recent entries to inspect")
    parser.add_argument("--ticker", default="", help="Optional ticker filter")
    parser.add_argument("--stage", default="", help="Optional stage filter")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    rows = load_recent_signal_entries(limit=max(1, args.limit))
    if args.ticker.strip():
        rows = [row for row in rows if str(row.get("ticker") or "") == args.ticker.strip()]
    if args.stage.strip():
        rows = [row for row in rows if str(row.get("stage") or "") == args.stage.strip()]

    if not rows:
        print("No signal journal entries found for that filter.")
        return 1

    stage_counts: Counter[str] = Counter(str(row.get("stage") or "unknown") for row in rows)
    ticker_counts: Counter[str] = Counter(str(row.get("ticker") or "") for row in rows if row.get("ticker"))

    print(f"Signal journal entries: {len(rows)}")
    print("Stages")
    for stage, count in stage_counts.most_common():
        print(f"  {stage}: {count}")
    print("Tickers")
    for ticker, count in ticker_counts.most_common(10):
        print(f"  {ticker}: {count}")
    print()
    print("Latest entries")
    for row in rows[-10:]:
        signal_context = row.get("signal_context") or {}
        order_request = row.get("order_request") or {}
        print(
            f"  {row.get('recorded_at')} {row.get('stage')} ticker={row.get('ticker')} "
            f"signal_id={row.get('signal_id')} queue_score={signal_context.get('queue_score')} "
            f"yes_price={order_request.get('yes_price')} max_cost={order_request.get('max_cost')} "
            f"notes={row.get('notes','')}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
