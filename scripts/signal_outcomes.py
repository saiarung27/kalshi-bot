#!/usr/bin/env python3
from __future__ import annotations

import argparse
from collections import defaultdict

from kalshi_bot.signal_journal import load_recent_signal_entries


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Summarize signal outcomes from the journal")
    parser.add_argument("--limit", type=int, default=200, help="Recent journal rows to inspect")
    parser.add_argument("--ticker", default="", help="Optional ticker filter")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    rows = load_recent_signal_entries(limit=max(1, args.limit))
    if args.ticker.strip():
        rows = [row for row in rows if str(row.get("ticker") or "") == args.ticker.strip()]
    if not rows:
        print("No signal journal entries found for that filter.")
        return 1

    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        signal_id = str(row.get("signal_id") or "")
        if not signal_id:
            continue
        grouped[signal_id].append(row)

    if not grouped:
        print("No signal IDs found in the selected journal rows.")
        return 1

    print(f"Signals summarized: {len(grouped)}")
    for signal_id, entries in list(grouped.items())[-10:]:
        entries = sorted(entries, key=lambda row: str(row.get("recorded_at") or ""))
        latest = entries[-1]
        ticker = str(latest.get("ticker") or "")
        stages = [str(entry.get("stage") or "") for entry in entries]
        unique_stages = ",".join(dict.fromkeys(stages))
        latest_sync = latest.get("sync_summary") or {}
        latest_fill = next(
            (entry.get("sync_summary") or {} for entry in reversed(entries) if str(entry.get("stage") or "") == "fill_execution"),
            {},
        )
        print(
            f"{signal_id} ticker={ticker} stages={unique_stages} "
            f"realized_pnl={latest_sync.get('realized_pnl_dollars', '')} "
            f"exposure={latest_sync.get('market_exposure_dollars', '')} "
            f"slippage_bps={latest_fill.get('slippage_bps', '')} "
            f"time_to_fill_s={latest_fill.get('time_to_fill_seconds', '')} "
            f"time_to_exit_s={latest_sync.get('time_to_exit_seconds', '')}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
