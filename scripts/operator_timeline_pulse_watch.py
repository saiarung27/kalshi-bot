#!/usr/bin/env python3
from __future__ import annotations

import argparse
import time
from datetime import datetime, timezone
from typing import Any

from kalshi_bot.config import settings
from kalshi_bot.utils.persistence import append_jsonl
from operator_timeline_pulse import gather_timeline_pulse, render_timeline_pulse


def _counts_signature(counts: dict[str, Any]) -> list[str]:
    return [f"{key}={counts[key]}" for key in sorted(counts)]


def _current_signature(rows: list[dict[str, Any]]) -> list[str]:
    return [
        "|".join(
            [
                str(row.get("_feed") or ""),
                str(row.get("_summary") or ""),
            ]
        )
        for row in rows
    ]


def _event_signature(rows: list[dict[str, Any]]) -> list[str]:
    return [
        "|".join(
            [
                str(row.get("recorded_at") or ""),
                str(row.get("section") or ""),
                str(row.get("change_type") or ""),
                str(row.get("item") or ""),
            ]
        )
        for row in rows
    ]


def print_changes(current: dict[str, Any], previous: dict[str, Any] | None) -> None:
    print("Changes since last refresh")
    if previous is None:
        print("  initial snapshot")
        return

    sections = [
        ("headline", [f"headline={current.get('current_items_count')}|{current.get('feeds_count')}|{current.get('timeline_events_count')}"], [f"headline={previous.get('current_items_count')}|{previous.get('feeds_count')}|{previous.get('timeline_events_count')}"]),
        ("feeds", _counts_signature(dict(current.get("counts") or {})), _counts_signature(dict(previous.get("counts") or {}))),
        ("top_current_items", _current_signature(list(current.get("top_current_items") or [])), _current_signature(list(previous.get("top_current_items") or []))),
        ("recent_timeline_events", _event_signature(list(current.get("recent_timeline_events") or [])), _event_signature(list(previous.get("recent_timeline_events") or []))),
    ]
    any_changes = False
    for label, current_sig, previous_sig in sections:
        added = [item for item in current_sig if item not in previous_sig]
        removed = [item for item in previous_sig if item not in current_sig]
        if not added and not removed:
            continue
        any_changes = True
        if added:
            print(f"  {label} added={len(added)}")
            for item in added[:3]:
                print(f"    + {item}")
        if removed:
            print(f"  {label} removed={len(removed)}")
            for item in removed[:3]:
                print(f"    - {item}")
    if not any_changes:
        print("  no material changes")


def collect_changes(current: dict[str, Any], previous: dict[str, Any] | None) -> list[dict[str, Any]]:
    if previous is None:
        return [{"section": "snapshot", "change_type": "initial", "item": "initial snapshot"}]

    changes: list[dict[str, Any]] = []
    current_headline = f"{current.get('current_items_count')}|{current.get('feeds_count')}|{current.get('timeline_events_count')}"
    previous_headline = f"{previous.get('current_items_count')}|{previous.get('feeds_count')}|{previous.get('timeline_events_count')}"
    if current_headline != previous_headline:
        changes.append(
            {
                "section": "headline",
                "change_type": "updated",
                "item": f"{previous_headline} -> {current_headline}",
            }
        )

    sections = [
        ("feeds", _counts_signature(dict(current.get("counts") or {})), _counts_signature(dict(previous.get("counts") or {}))),
        ("top_current_items", _current_signature(list(current.get("top_current_items") or [])), _current_signature(list(previous.get("top_current_items") or []))),
        ("recent_timeline_events", _event_signature(list(current.get("recent_timeline_events") or [])), _event_signature(list(previous.get("recent_timeline_events") or []))),
    ]
    for label, current_rows, previous_rows in sections:
        added = [item for item in current_rows if item not in previous_rows]
        removed = [item for item in previous_rows if item not in current_rows]
        for item in added:
            changes.append({"section": label, "change_type": "added", "item": item})
        for item in removed:
            changes.append({"section": label, "change_type": "removed", "item": item})
    return changes


def log_changes(snapshot: dict[str, Any], changes: list[dict[str, Any]]) -> None:
    if not changes:
        return
    generated_at = str(snapshot.get("generated_at") or datetime.now(timezone.utc).isoformat())
    headline = (
        int(snapshot.get("current_items_count") or 0),
        int(snapshot.get("feeds_count") or 0),
        int(snapshot.get("timeline_events_count") or 0),
    )
    for change in changes:
        append_jsonl(
            str(settings.operator_timeline_pulse_log_file),
            {
                "recorded_at": generated_at,
                "section": change.get("section"),
                "change_type": change.get("change_type"),
                "item": change.get("item"),
                "headline": headline,
                "feed": snapshot.get("feed"),
                "ticker": snapshot.get("ticker"),
            },
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Refresh the compact operator timeline pulse in a loop.")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--limit", type=int, default=500, help="Max rows/events to load")
    parser.add_argument("--top", type=int, default=8, help="Timeline items to inspect")
    parser.add_argument("--event-top", type=int, default=8, help="Recent timeline events to show")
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
        help="Optional current-timeline feed filter",
    )
    parser.add_argument("--ticker", default="", help="Optional ticker substring filter")
    parser.add_argument("--interval", type=float, default=20.0, help="Refresh interval in seconds")
    parser.add_argument("--max-cycles", type=int, default=0, help="Optional max refresh cycles; 0 means forever")
    parser.add_argument("--no-log", action="store_true", help="Do not append timeline pulse change events to disk")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    cycle = 0
    previous: dict[str, Any] | None = None

    while True:
        cycle += 1
        snapshot = gather_timeline_pulse(
            minutes=args.minutes,
            limit=args.limit,
            top=args.top,
            event_top=args.event_top,
            feed=args.feed,
            ticker=args.ticker,
        )
        print(f"\n{'=' * 14} TIMELINE PULSE {cycle} {'=' * 14}")
        print(f"Refreshed at {datetime.now(timezone.utc).isoformat()}")
        render_timeline_pulse(snapshot)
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
