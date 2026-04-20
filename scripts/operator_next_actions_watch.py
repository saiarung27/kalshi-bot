#!/usr/bin/env python3
from __future__ import annotations

import argparse
import time
from datetime import datetime, timezone

from kalshi_bot.config import settings
from kalshi_bot.utils.persistence import append_jsonl
from operator_next_actions import gather_next_actions, render_next_actions


def print_changes(current: dict, previous: dict | None) -> None:
    print("Changes since last refresh")
    if previous is None:
        print("  initial snapshot")
        return

    current_actions = list(current.get("actions") or [])
    previous_actions = list(previous.get("actions") or [])
    added = [item for item in current_actions if item not in previous_actions]
    removed = [item for item in previous_actions if item not in current_actions]
    if not added and not removed:
        print("  no material changes")
        return
    if added:
        print(f"  actions added={len(added)}")
        for item in added[:3]:
            print(f"    + {item}")
    if removed:
        print(f"  actions removed={len(removed)}")
        for item in removed[:3]:
            print(f"    - {item}")


def collect_changes(current: dict, previous: dict | None) -> list[dict]:
    if previous is None:
        return [{"section": "snapshot", "change_type": "initial", "item": "initial snapshot"}]
    current_actions = list(current.get("actions") or [])
    previous_actions = list(previous.get("actions") or [])
    changes: list[dict] = []
    for item in current_actions:
        if item not in previous_actions:
            changes.append({"section": "actions", "change_type": "added", "item": item})
    for item in previous_actions:
        if item not in current_actions:
            changes.append({"section": "actions", "change_type": "removed", "item": item})
    return changes


def log_changes(snapshot: dict, changes: list[dict]) -> None:
    if not changes:
        return
    generated_at = str(snapshot.get("generated_at") or datetime.now(timezone.utc).isoformat())
    for change in changes:
        append_jsonl(
            str(settings.operator_next_actions_log_file),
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
    parser = argparse.ArgumentParser(description="Refresh the operator next-actions checklist in a loop.")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--top", type=int, default=5, help="Rows to inspect")
    parser.add_argument("--limit", type=int, default=500, help="Max durable-feed rows to load")
    parser.add_argument("--interval", type=float, default=20.0, help="Refresh interval in seconds")
    parser.add_argument("--max-cycles", type=int, default=0, help="Optional max refresh cycles; 0 means forever")
    parser.add_argument("--no-log", action="store_true", help="Do not append next-actions change events to disk")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    cycle = 0
    previous: dict | None = None

    while True:
        cycle += 1
        snapshot = gather_next_actions(minutes=args.minutes, top=args.top, limit=args.limit)
        print(f"\n{'=' * 14} NEXT ACTIONS {cycle} {'=' * 14}")
        print(f"Refreshed at {datetime.now(timezone.utc).isoformat()}")
        render_next_actions(snapshot)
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
