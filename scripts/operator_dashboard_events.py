#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from kalshi_bot.config import settings


def _parse_recorded_at(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _load_events(limit: int) -> list[dict[str, Any]]:
    path = settings.operator_dashboard_event_log_file
    if not path.exists():
        return []
    events: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return events[-limit:]


def _filter_events(events: list[dict[str, Any]], minutes: int, section: str) -> list[dict[str, Any]]:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    filtered: list[dict[str, Any]] = []
    for event in events:
        if section != "all" and str(event.get("section") or "") != section:
            continue
        recorded_at = _parse_recorded_at(str(event.get("recorded_at") or ""))
        if recorded_at is None or recorded_at < cutoff:
            continue
        filtered.append(event)
    return filtered


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Review recent operator dashboard change events.")
    parser.add_argument("--limit", type=int, default=200, help="Max events to load from disk")
    parser.add_argument("--minutes", type=int, default=60, help="Only show events from the recent window")
    parser.add_argument(
        "--section",
        choices=["all", "snapshot", "readiness", "queue", "watch", "promotion"],
        default="all",
        help="Filter to a specific dashboard section",
    )
    parser.add_argument("--top", type=int, default=10, help="Recent events to print")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    events = _filter_events(
        _load_events(max(1, args.limit)),
        minutes=max(1, args.minutes),
        section=args.section,
    )
    print("Operator dashboard events")
    print(f"Window: last {max(1, args.minutes)}m")
    print(f"Section: {args.section}")
    print(f"Loaded: {len(events)}")
    print()

    if not events:
        print("No dashboard change events in the selected window.")
        return 0

    recent = events[-max(1, args.top) :]
    for event in recent:
        if str(event.get("section") or "") == "readiness":
            print(
                f"{event.get('recorded_at','')} section=readiness "
                f"type={event.get('change_type','')} "
                f"ready={event.get('ready_for_live_trading')} "
                f"risk_ok={event.get('risk_ok')} "
                f"kill_switch={event.get('kill_switch_enabled')} "
                f"orders_last_hour={event.get('orders_last_hour')} "
                f"reconcile_mismatches={event.get('reconcile_mismatch_count')} "
                f"blockers={','.join(event.get('blockers') or []) or 'none'}"
            )
            continue
        print(
            f"{event.get('recorded_at','')} section={event.get('section','')} "
            f"type={event.get('change_type','')} item={event.get('item','')}"
        )

    print()
    counts: dict[tuple[str, str], int] = {}
    for event in events:
        key = (str(event.get("section") or ""), str(event.get("change_type") or ""))
        counts[key] = counts.get(key, 0) + 1

    print("Counts")
    for (section, change_type), count in sorted(counts.items()):
        print(f"  {section} {change_type}={count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
