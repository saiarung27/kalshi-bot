#!/usr/bin/env python3
from __future__ import annotations

import argparse
import time
from datetime import datetime, timezone
from typing import Any

from kalshi_bot.config import settings
from kalshi_bot.utils.persistence import append_jsonl
from operator_timeline import gather_timeline, render_timeline


def _timeline_signature(rows: list[dict[str, Any]]) -> list[str]:
    return [
        "|".join(
            [
                str(row.get("recorded_at") or ""),
                str(row.get("_feed") or ""),
                str(row.get("_summary") or ""),
            ]
        )
        for row in rows
    ]


def print_changes(current: dict[str, Any], previous: dict[str, Any] | None) -> None:
    print("Changes since last refresh")
    if previous is None:
        print("  initial snapshot")
        return

    current_sig = _timeline_signature(current.get("events") or [])
    previous_sig = _timeline_signature(previous.get("events") or [])
    added = [item for item in current_sig if item not in previous_sig]
    removed = [item for item in previous_sig if item not in current_sig]

    if not added and not removed:
        print("  no material changes")
        return
    if added:
        print(f"  added={len(added)}")
        for item in added[:5]:
            print(f"    + {item}")
    if removed:
        print(f"  removed={len(removed)}")
        for item in removed[:5]:
            print(f"    - {item}")


def collect_changes(current: dict[str, Any], previous: dict[str, Any] | None) -> list[dict[str, Any]]:
    if previous is None:
        return [{"section": "snapshot", "change_type": "initial", "item": "initial snapshot"}]
    current_sig = _timeline_signature(current.get("events") or [])
    previous_sig = _timeline_signature(previous.get("events") or [])
    changes: list[dict[str, Any]] = []
    for item in [item for item in current_sig if item not in previous_sig]:
        changes.append({"section": "timeline", "change_type": "added", "item": item})
    for item in [item for item in previous_sig if item not in current_sig]:
        changes.append({"section": "timeline", "change_type": "removed", "item": item})
    return changes


def log_changes(snapshot: dict[str, Any], changes: list[dict[str, Any]]) -> None:
    if not changes:
        return
    generated_at = str(snapshot.get("generated_at") or datetime.now(timezone.utc).isoformat())
    for change in changes:
        append_jsonl(
            str(settings.operator_timeline_log_file),
            {
                "recorded_at": generated_at,
                "section": change.get("section"),
                "change_type": change.get("change_type"),
                "item": change.get("item"),
                "minutes": snapshot.get("minutes"),
                "top": snapshot.get("top"),
                "feed": snapshot.get("feed"),
                "ticker": snapshot.get("ticker"),
            },
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Refresh the operator timeline in a loop.")
    parser.add_argument("--limit", type=int, default=500, help="Max rows to load per feed")
    parser.add_argument("--minutes", type=int, default=240, help="Only show rows from the recent window")
    parser.add_argument("--top", type=int, default=40, help="Timeline rows to print")
    parser.add_argument(
        "--feed",
        choices=[
            "all",
            "dashboard",
            "attention",
            "attention_trend",
            "attention_overview",
            "control_center",
            "control_pulse",
            "brief",
            "next_actions",
            "promotion_watch",
        ],
        default="all",
        help="Optional single-feed filter",
    )
    parser.add_argument("--ticker", default="", help="Optional ticker substring filter")
    parser.add_argument("--interval", type=float, default=20.0, help="Refresh interval in seconds")
    parser.add_argument("--max-cycles", type=int, default=0, help="Optional max refresh cycles; 0 means forever")
    parser.add_argument("--no-log", action="store_true", help="Do not append timeline change events to disk")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    cycle = 0
    previous: dict[str, Any] | None = None

    while True:
        cycle += 1
        snapshot = gather_timeline(
            limit=args.limit,
            minutes=args.minutes,
            top=args.top,
            feed=args.feed,
            ticker=args.ticker,
        )
        print(f"\n{'=' * 16} OPERATOR TIMELINE {cycle} {'=' * 16}")
        print(f"Refreshed at {datetime.now(timezone.utc).isoformat()}")
        render_timeline(snapshot)
        print()
        print_changes(snapshot, previous)
        changes = collect_changes(snapshot, previous)
        if not args.no_log:
            log_changes(snapshot, changes)
        previous = snapshot

        if args.max_cycles > 0 and cycle >= args.max_cycles:
            break
        time.sleep(max(1.0, float(args.interval)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
