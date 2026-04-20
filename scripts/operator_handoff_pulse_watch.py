#!/usr/bin/env python3
from __future__ import annotations

import argparse
import time
from datetime import datetime, timezone
from typing import Any

from kalshi_bot.config import settings
from kalshi_bot.utils.persistence import append_jsonl
from operator_handoff_pulse import gather_handoff_pulse, render_handoff_pulse


def _action_signature(rows: list[str]) -> list[str]:
    return [str(row) for row in rows]


def _queue_signature(rows: list[dict[str, Any]]) -> list[str]:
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


def _focus_signature(rows: list[dict[str, Any]]) -> list[str]:
    return [
        "|".join(
            [
                str(row.get("ticker") or ""),
                f"{float(row.get('focus_score') or 0.0):.1f}",
                f"{float(row.get('attention_score') or 0.0):.1f}",
            ]
        )
        for row in rows
    ]


def _timeline_signature(rows: list[dict[str, Any]]) -> list[str]:
    return [
        "|".join(
            [
                str(row.get("_feed") or ""),
                str(row.get("_summary") or ""),
            ]
        )
        for row in rows
    ]


def _event_signature(rows: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [
        "|".join(
            [
                label,
                str(row.get("recorded_at") or ""),
                str(row.get("section") or ""),
                str(row.get("change_type") or ""),
                str(row.get("item") or ""),
            ]
        )
        for label, row in rows
    ]


def print_changes(current: dict[str, Any], previous: dict[str, Any] | None) -> None:
    print("Changes since last refresh")
    if previous is None:
        print("  initial snapshot")
        return

    current_events = [("mission", row) for row in list(current.get("mission_events") or [])] + [
        ("pulse", row) for row in list(current.get("pulse_events") or [])
    ]
    previous_events = [("mission", row) for row in list(previous.get("mission_events") or [])] + [
        ("pulse", row) for row in list(previous.get("pulse_events") or [])
    ]

    sections = [
        (
            "headline",
            [
                (
                    f"{len(current.get('queue_rows') or [])}|{int(current.get('timeline_items_count') or 0)}|"
                    f"{len(current.get('focus_rows') or [])}|{len(current.get('actions') or [])}|"
                    f"{len(current.get('mission_events') or []) + len(current.get('pulse_events') or [])}"
                )
            ],
            [
                (
                    f"{len(previous.get('queue_rows') or [])}|{int(previous.get('timeline_items_count') or 0)}|"
                    f"{len(previous.get('focus_rows') or [])}|{len(previous.get('actions') or [])}|"
                    f"{len(previous.get('mission_events') or []) + len(previous.get('pulse_events') or [])}"
                )
            ],
        ),
        ("actions", _action_signature(list(current.get("actions") or [])), _action_signature(list(previous.get("actions") or []))),
        ("queue", _queue_signature(list(current.get("queue_rows") or [])), _queue_signature(list(previous.get("queue_rows") or []))),
        ("focus", _focus_signature(list(current.get("focus_rows") or [])), _focus_signature(list(previous.get("focus_rows") or []))),
        ("timeline", _timeline_signature(list(current.get("timeline_rows") or [])), _timeline_signature(list(previous.get("timeline_rows") or []))),
        ("events", _event_signature(current_events), _event_signature(previous_events)),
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

    current_events = [("mission", row) for row in list(current.get("mission_events") or [])] + [
        ("pulse", row) for row in list(current.get("pulse_events") or [])
    ]
    previous_events = [("mission", row) for row in list(previous.get("mission_events") or [])] + [
        ("pulse", row) for row in list(previous.get("pulse_events") or [])
    ]

    changes: list[dict[str, Any]] = []
    current_headline = (
        f"{len(current.get('queue_rows') or [])}|{int(current.get('timeline_items_count') or 0)}|"
        f"{len(current.get('focus_rows') or [])}|{len(current.get('actions') or [])}|"
        f"{len(current.get('mission_events') or []) + len(current.get('pulse_events') or [])}"
    )
    previous_headline = (
        f"{len(previous.get('queue_rows') or [])}|{int(previous.get('timeline_items_count') or 0)}|"
        f"{len(previous.get('focus_rows') or [])}|{len(previous.get('actions') or [])}|"
        f"{len(previous.get('mission_events') or []) + len(previous.get('pulse_events') or [])}"
    )
    if current_headline != previous_headline:
        changes.append({"section": "headline", "change_type": "updated", "item": f"{previous_headline} -> {current_headline}"})

    sections = [
        ("actions", _action_signature(list(current.get("actions") or [])), _action_signature(list(previous.get("actions") or []))),
        ("queue", _queue_signature(list(current.get("queue_rows") or [])), _queue_signature(list(previous.get("queue_rows") or []))),
        ("focus", _focus_signature(list(current.get("focus_rows") or [])), _focus_signature(list(previous.get("focus_rows") or []))),
        ("timeline", _timeline_signature(list(current.get("timeline_rows") or [])), _timeline_signature(list(previous.get("timeline_rows") or []))),
        ("events", _event_signature(current_events), _event_signature(previous_events)),
    ]
    for label, current_sig, previous_sig in sections:
        for item in [item for item in current_sig if item not in previous_sig]:
            changes.append({"section": label, "change_type": "added", "item": item})
        for item in [item for item in previous_sig if item not in current_sig]:
            changes.append({"section": label, "change_type": "removed", "item": item})
    return changes


def log_changes(snapshot: dict[str, Any], changes: list[dict[str, Any]]) -> None:
    if not changes:
        return
    generated_at = str(snapshot.get("generated_at") or datetime.now(timezone.utc).isoformat())
    for change in changes:
        append_jsonl(
            str(settings.operator_handoff_pulse_log_file),
            {
                "recorded_at": generated_at,
                "section": change.get("section"),
                "change_type": change.get("change_type"),
                "item": change.get("item"),
                "minutes": snapshot.get("minutes"),
                "top": snapshot.get("top"),
                "event_top": snapshot.get("event_top"),
            },
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Refresh the compact operator handoff pulse in a loop.")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--top", type=int, default=5, help="Rows to show per section")
    parser.add_argument("--limit", type=int, default=500, help="Max rows/events to load per feed")
    parser.add_argument("--event-top", type=int, default=6, help="Recent event rows to show")
    parser.add_argument("--interval", type=float, default=20.0, help="Refresh interval in seconds")
    parser.add_argument("--max-cycles", type=int, default=0, help="Optional max refresh cycles; 0 means forever")
    parser.add_argument("--no-log", action="store_true", help="Do not append handoff pulse events to disk")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    cycle = 0
    previous: dict[str, Any] | None = None

    while True:
        cycle += 1
        snapshot = gather_handoff_pulse(
            minutes=args.minutes,
            top=args.top,
            limit=args.limit,
            event_top=args.event_top,
        )
        print(f"\n{'=' * 14} HANDOFF PULSE {cycle} {'=' * 14}")
        print(f"Refreshed at {datetime.now(timezone.utc).isoformat()}")
        render_handoff_pulse(snapshot)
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
