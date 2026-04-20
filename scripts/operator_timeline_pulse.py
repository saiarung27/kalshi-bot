#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from kalshi_bot.config import settings
from operator_timeline import gather_timeline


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


def _recent_events(rows: list[dict[str, Any]], minutes: int) -> list[dict[str, Any]]:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    filtered: list[dict[str, Any]] = []
    for row in rows:
        recorded_at = _parse_recorded_at(str(row.get("recorded_at") or ""))
        if recorded_at is None or recorded_at < cutoff:
            continue
        filtered.append(row)
    return filtered


def _event_priority(row: dict[str, Any]) -> float:
    feed = str(row.get("_feed") or "")
    change_type = str(row.get("change_type") or "")
    score = 0.0
    if feed == "attention":
        score += 100.0 + _safe_float(row.get("attention_score"))
    elif feed == "promotion_watch":
        score += 85.0 - min(50.0, _safe_float(row.get("promotion_distance")))
    elif feed == "attention_trend":
        score += 70.0 + abs(_safe_float(row.get("attention_delta") or row.get("delta")))
    else:
        score += 40.0
    if change_type == "added":
        score += 10.0
    if change_type == "removed":
        score -= 5.0
    return score


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Compact pulse view for the unified operator timeline.")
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
    return parser


def gather_timeline_pulse(minutes: int, limit: int, top: int, event_top: int, feed: str, ticker: str) -> dict[str, Any]:
    snapshot = gather_timeline(
        limit=max(1, limit),
        minutes=max(1, minutes),
        top=max(1, top),
        feed=feed,
        ticker=ticker,
    )
    current_events = list(snapshot.get("events") or [])
    timeline_events = _recent_events(_load_events(max(1, limit)), minutes=max(1, minutes))
    counts = dict(snapshot.get("counts") or {})
    ranked_current = sorted(current_events, key=_event_priority, reverse=True)[: max(1, top)]
    recent_timeline_events = timeline_events[-max(1, event_top) :]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "minutes": max(1, minutes),
        "limit": max(1, limit),
        "top": max(1, top),
        "event_top": max(1, event_top),
        "feed": feed,
        "ticker": str(ticker or "").strip(),
        "current_items_count": len(current_events),
        "feeds_count": len(counts),
        "timeline_events_count": len(timeline_events),
        "counts": counts,
        "top_current_items": ranked_current,
        "recent_timeline_events": recent_timeline_events,
    }


def render_timeline_pulse(snapshot: dict[str, Any]) -> None:
    print("Operator timeline pulse")
    print(f"Window: last {int(snapshot.get('minutes') or 0)}m")
    print(f"Feed: {snapshot.get('feed','all')}")
    if snapshot.get("ticker"):
        print(f"Ticker: {snapshot.get('ticker')}")
    print()

    print("Headline")
    print(
        f"  current_items={int(snapshot.get('current_items_count') or 0)} "
        f"feeds={int(snapshot.get('feeds_count') or 0)} "
        f"timeline_events={int(snapshot.get('timeline_events_count') or 0)}"
    )
    print()

    print("Busiest feeds")
    counts = dict(snapshot.get("counts") or {})
    if not counts:
        print("  none")
    else:
        for feed_name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[: int(snapshot.get("top") or 1)]:
            print(f"  {feed_name}={count}")
    print()

    print("Top current items")
    top_current_items = list(snapshot.get("top_current_items") or [])
    if not top_current_items:
        print("  none")
    else:
        for row in top_current_items:
            print(f"  [{row.get('_feed','')}] {row.get('_summary','')}")
    print()

    print("Recent timeline changes")
    recent_timeline_events = list(snapshot.get("recent_timeline_events") or [])
    if not recent_timeline_events:
        print("  none")
    else:
        for row in recent_timeline_events:
            print(
                f"  {row.get('recorded_at','')} section={row.get('section','')} "
                f"type={row.get('change_type','')} feed={row.get('feed','')} item={row.get('item','')}"
            )
    return None


def main() -> int:
    args = build_parser().parse_args()
    snapshot = gather_timeline_pulse(
        minutes=args.minutes,
        limit=args.limit,
        top=args.top,
        event_top=args.event_top,
        feed=args.feed,
        ticker=args.ticker,
    )
    render_timeline_pulse(snapshot)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
