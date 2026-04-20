#!/usr/bin/env python3
from __future__ import annotations

import argparse
import time
from datetime import datetime, timezone

from kalshi_bot.config import settings
from kalshi_bot.utils.persistence import append_jsonl
from operator_brief import gather_brief, render_brief


def _queue_signature(rows: list[dict]) -> list[str]:
    return [
        "|".join(
            [
                str(row.get("ticker") or ""),
                str((row.get("candidate") or {}).get("trade_side") or "yes"),
                f"{float((row.get('candidate') or {}).get('edge_bps') or 0.0):.1f}",
            ]
        )
        for row in rows
    ]


def _attention_signature(rows: list[dict]) -> list[str]:
    return [
        "|".join(
            [
                str(row.get("ticker") or ""),
                f"{float(row.get('attention_score') or 0.0):.1f}",
            ]
        )
        for row in rows
    ]


def _feed_signature(rows: list[dict]) -> list[str]:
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


def print_changes(current: dict, previous: dict | None) -> None:
    print("Changes since last refresh")
    if previous is None:
        print("  initial snapshot")
        return

    sections = [
        ("queue", _queue_signature(current.get("queue_rows") or []), _queue_signature(previous.get("queue_rows") or [])),
        ("attention", _attention_signature(current.get("attention_rows") or []), _attention_signature(previous.get("attention_rows") or [])),
        ("dashboard_feed", _feed_signature(current.get("dashboard_events") or []), _feed_signature(previous.get("dashboard_events") or [])),
        ("control_feed", _feed_signature(current.get("control_events") or []), _feed_signature(previous.get("control_events") or [])),
        ("pulse_feed", _feed_signature(current.get("pulse_events") or []), _feed_signature(previous.get("pulse_events") or [])),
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


def collect_changes(current: dict, previous: dict | None) -> list[dict]:
    if previous is None:
        return [{"section": "snapshot", "change_type": "initial", "item": "initial snapshot"}]
    changes: list[dict] = []
    sections = [
        ("queue", _queue_signature(current.get("queue_rows") or []), _queue_signature(previous.get("queue_rows") or [])),
        ("attention", _attention_signature(current.get("attention_rows") or []), _attention_signature(previous.get("attention_rows") or [])),
        ("dashboard_feed", _feed_signature(current.get("dashboard_events") or []), _feed_signature(previous.get("dashboard_events") or [])),
        ("control_feed", _feed_signature(current.get("control_events") or []), _feed_signature(previous.get("control_events") or [])),
        ("pulse_feed", _feed_signature(current.get("pulse_events") or []), _feed_signature(previous.get("pulse_events") or [])),
    ]
    for label, current_sig, previous_sig in sections:
        added = [item for item in current_sig if item not in previous_sig]
        removed = [item for item in previous_sig if item not in current_sig]
        for item in added:
            changes.append({"section": label, "change_type": "added", "item": item})
        for item in removed:
            changes.append({"section": label, "change_type": "removed", "item": item})
    return changes


def log_changes(snapshot: dict, changes: list[dict]) -> None:
    if not changes:
        return
    generated_at = str(snapshot.get("generated_at") or datetime.now(timezone.utc).isoformat())
    for change in changes:
        append_jsonl(
            str(settings.operator_brief_log_file),
            {
                "recorded_at": generated_at,
                "section": change.get("section"),
                "change_type": change.get("change_type"),
                "item": change.get("item"),
                "minutes": snapshot.get("minutes"),
                "top": snapshot.get("top"),
            },
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Refresh the operator brief in a loop.")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--top", type=int, default=5, help="Rows to show in each section")
    parser.add_argument("--limit", type=int, default=500, help="Max rows to load from each durable feed")
    parser.add_argument("--interval", type=float, default=20.0, help="Refresh interval in seconds")
    parser.add_argument("--max-cycles", type=int, default=0, help="Optional max refresh cycles; 0 means forever")
    parser.add_argument("--no-log", action="store_true", help="Do not append brief change events to disk")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    cycle = 0
    previous: dict | None = None

    while True:
        cycle += 1
        snapshot = gather_brief(minutes=args.minutes, top=args.top, limit=args.limit)
        print(f"\n{'=' * 16} OPERATOR BRIEF {cycle} {'=' * 16}")
        print(f"Refreshed at {datetime.now(timezone.utc).isoformat()}")
        render_brief(snapshot)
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
