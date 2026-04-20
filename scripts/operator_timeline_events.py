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
    path = settings.operator_timeline_log_file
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


def _recent_events(rows: list[dict[str, Any]], minutes: int, section: str, feed: str) -> list[dict[str, Any]]:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    filtered: list[dict[str, Any]] = []
    for row in rows:
        if section != "all" and str(row.get("section") or "") != section:
            continue
        if feed != "all" and str(row.get("feed") or "") != feed:
            continue
        recorded_at = _parse_recorded_at(str(row.get("recorded_at") or ""))
        if recorded_at is None or recorded_at < cutoff:
            continue
        filtered.append(row)
    return filtered


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Review operator timeline change events.")
    parser.add_argument("--limit", type=int, default=500, help="Max events to load from disk")
    parser.add_argument("--minutes", type=int, default=240, help="Only show recent events")
    parser.add_argument("--top", type=int, default=20, help="Recent events to print")
    parser.add_argument("--section", choices=["all", "snapshot", "timeline"], default="all")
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
        help="Optional feed filter matching the watched timeline scope",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    events = _recent_events(
        _load_events(max(1, args.limit)),
        minutes=max(1, args.minutes),
        section=args.section,
        feed=args.feed,
    )

    print("Operator timeline events")
    print(f"Window: last {max(1, args.minutes)}m")
    print(f"Section: {args.section}")
    print(f"Feed: {args.feed}")
    print(f"Loaded: {len(events)}")
    print()

    if not events:
        print("No timeline events in the selected window.")
        return 0

    for row in events[-max(1, args.top) :]:
        print(
            f"{row.get('recorded_at','')} section={row.get('section','')} "
            f"type={row.get('change_type','')} feed={row.get('feed','')} item={row.get('item','')}"
        )

    print()
    counts: dict[tuple[str, str], int] = {}
    for row in events:
        key = (str(row.get("section") or ""), str(row.get("change_type") or ""))
        counts[key] = counts.get(key, 0) + 1

    print("Counts")
    for (section, change_type), count in sorted(counts.items()):
        print(f"  {section} {change_type}={count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
