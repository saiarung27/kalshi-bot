#!/usr/bin/env python3
from __future__ import annotations

import argparse
import time
from datetime import datetime, timezone

from kalshi_bot.config import settings
from kalshi_bot.utils.persistence import append_jsonl
from operator_dashboard import gather_dashboard
from operator_pulse import build_attention_board, load_recent_dashboard_events


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Watch the operator attention board and emit alerts for high-score names.")
    parser.add_argument("--top", type=int, default=5, help="Current dashboard rows to inspect")
    parser.add_argument("--minutes", type=int, default=60, help="Recent event window")
    parser.add_argument("--event-limit", type=int, default=500, help="How many dashboard events to load from disk")
    parser.add_argument("--interval", type=float, default=15.0, help="Refresh interval in seconds")
    parser.add_argument("--max-cycles", type=int, default=0, help="Optional max refresh cycles; 0 means forever")
    parser.add_argument(
        "--min-score",
        type=float,
        default=settings.operator_attention_min_score,
        help="Minimum attention score required for an alert",
    )
    parser.add_argument("--no-log", action="store_true", help="Do not append alerts to the attention alert log")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    seen: set[str] = set()
    cycle = 0

    while True:
        cycle += 1
        snapshot = gather_dashboard(top=max(1, args.top), minutes=max(1, args.minutes))
        events = load_recent_dashboard_events(limit=max(1, args.event_limit), minutes=max(1, args.minutes))
        board = build_attention_board(snapshot, events)
        now = datetime.now(timezone.utc).isoformat()

        print(f"\n{'=' * 20} ATTENTION CYCLE {cycle} {'=' * 20}")
        print(f"Refreshed at {now}")

        emitted = 0
        for row in board:
            score = float(row.get("attention_score") or 0.0)
            if score < float(args.min_score):
                continue
            key = f"{row.get('ticker','')}|{row.get('side','yes')}|{score:.2f}|{','.join(row.get('reasons') or [])}"
            if key in seen:
                continue
            seen.add(key)
            emitted += 1
            print(
                f"[attention] ticker={row.get('ticker','')} side={str(row.get('side') or 'yes').upper()} "
                f"score={score:.1f} edge={float(row.get('edge_bps') or 0.0):+.0f}bps "
                f"conf={float(row.get('confidence') or 0.0):.2f} "
                f"tradeable={'yes' if row.get('tradeable_now') else 'no'} "
                f"distance={float(row.get('promotion_distance') or 0.0):.2f} "
                f"reasons={','.join(row.get('reasons') or [])}"
            )
            if not args.no_log:
                append_jsonl(
                    str(settings.operator_attention_alert_log_file),
                    {
                        "recorded_at": now,
                        "ticker": row.get("ticker"),
                        "side": row.get("side"),
                        "attention_score": round(score, 2),
                        "edge_bps": row.get("edge_bps"),
                        "confidence": row.get("confidence"),
                        "tradeable_now": row.get("tradeable_now"),
                        "promotion_distance": row.get("promotion_distance"),
                        "history_samples": row.get("history_samples"),
                        "history_score": row.get("history_score"),
                        "family_score": row.get("family_score"),
                        "recent_event_priority": row.get("recent_event_priority"),
                        "recent_event_count": row.get("recent_event_count"),
                        "change_types": row.get("change_types"),
                        "blockers": row.get("blockers"),
                        "reasons": row.get("reasons"),
                    },
                )
        if emitted == 0:
            print("No new attention alerts this cycle.")

        if args.max_cycles > 0 and cycle >= args.max_cycles:
            break
        time.sleep(max(1.0, float(args.interval)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
