#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from operator_control_center import gather_control_center
from kalshi_bot.config import settings
from kalshi_bot.utils.persistence import append_jsonl


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _parse_recorded_at(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _load_events(limit: int) -> list[dict[str, Any]]:
    path = settings.operator_control_center_log_file
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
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


def _recent_events(rows: list[dict[str, Any]], minutes: int) -> list[dict[str, Any]]:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    filtered: list[dict[str, Any]] = []
    for row in rows:
        recorded_at = _parse_recorded_at(str(row.get("recorded_at") or ""))
        if recorded_at is None or recorded_at < cutoff:
            continue
        filtered.append(row)
    return filtered


def _pulse_snapshot(top: int, minutes: int, limit: int) -> dict[str, Any]:
    snapshot = gather_control_center(top=max(1, top), minutes=max(1, minutes), limit=max(1, limit))
    events = _recent_events(_load_events(max(1, limit)), minutes=max(1, minutes))
    queue_rows = list(snapshot.get("queue_rows") or [])
    highest_signal: list[str] = []
    seen: set[str] = set()
    for row in queue_rows:
        ticker = str(row.get("ticker") or "")
        if not ticker or ticker in seen:
            continue
        seen.add(ticker)
        candidate = row.get("candidate") or {}
        highest_signal.append(
            "|".join(
                [
                    ticker,
                    str(candidate.get("trade_side") or "yes"),
                    f"{_safe_float(candidate.get('edge_bps')):.1f}",
                    f"{_safe_float(row.get('queue_score')):.1f}",
                ]
            )
        )
        if len(highest_signal) >= max(1, top):
            break
    recent_changes = [
        "|".join(
            [
                str(row.get("section") or ""),
                str(row.get("change_type") or ""),
                str(row.get("item") or ""),
            ]
        )
        for row in events[-max(1, top) :]
    ]
    return {
        "generated_at": snapshot.get("generated_at"),
        "headline": (
            len(snapshot.get("queue_rows") or []),
            len(snapshot.get("promotion_rows") or []),
            len(snapshot.get("attention_rows") or []),
            len(snapshot.get("trend_rows") or []),
            len(snapshot.get("overlap") or []),
        ),
        "highest_signal": highest_signal,
        "recent_changes": recent_changes,
    }


def print_changes(current: dict[str, Any], previous: dict[str, Any] | None) -> None:
    print("Changes since last refresh")
    if previous is None:
        print("  initial snapshot")
        return

    if current.get("headline") != previous.get("headline"):
        print(f"  headline {previous.get('headline')} -> {current.get('headline')}")

    sections = [
        ("highest_signal", list(current.get("highest_signal") or []), list(previous.get("highest_signal") or [])),
        ("recent_changes", list(current.get("recent_changes") or []), list(previous.get("recent_changes") or [])),
    ]
    any_changes = current.get("headline") != previous.get("headline")
    for label, current_rows, previous_rows in sections:
        added = [item for item in current_rows if item not in previous_rows]
        removed = [item for item in previous_rows if item not in current_rows]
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
    if current.get("headline") != previous.get("headline"):
        changes.append(
            {
                "section": "headline",
                "change_type": "updated",
                "item": f"{previous.get('headline')} -> {current.get('headline')}",
            }
        )

    sections = [
        ("highest_signal", list(current.get("highest_signal") or []), list(previous.get("highest_signal") or [])),
        ("recent_changes", list(current.get("recent_changes") or []), list(previous.get("recent_changes") or [])),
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
    for change in changes:
        append_jsonl(
            str(settings.operator_control_center_pulse_log_file),
            {
                "recorded_at": generated_at,
                "section": change.get("section"),
                "change_type": change.get("change_type"),
                "item": change.get("item"),
                "headline": snapshot.get("headline"),
            },
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Refresh the compact control-center pulse in a loop.")
    parser.add_argument("--top", type=int, default=5, help="Rows to inspect in current state")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--limit", type=int, default=500, help="Max alert rows and events to load")
    parser.add_argument("--interval", type=float, default=20.0, help="Refresh interval in seconds")
    parser.add_argument("--max-cycles", type=int, default=0, help="Optional max refresh cycles; 0 means forever")
    parser.add_argument("--no-log", action="store_true", help="Do not append pulse change events to disk")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    cycle = 0
    previous: dict[str, Any] | None = None

    while True:
        cycle += 1
        snapshot = _pulse_snapshot(top=args.top, minutes=args.minutes, limit=args.limit)
        print(f"\n{'=' * 14} CONTROL PULSE {cycle} {'=' * 14}")
        print(f"Refreshed at {datetime.now(timezone.utc).isoformat()}")
        print(f"Headline: {snapshot.get('headline')}")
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
