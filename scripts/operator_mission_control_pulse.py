#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from kalshi_bot.config import settings
from operator_mission_control import gather_mission_control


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
    path = settings.operator_mission_control_log_file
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Compact pulse view for top-level operator mission control.")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--top", type=int, default=6, help="Rows to inspect in current state")
    parser.add_argument("--limit", type=int, default=500, help="Max rows/events to load per feed")
    parser.add_argument("--event-top", type=int, default=8, help="Recent mission-control events to show")
    return parser


def gather_mission_control_pulse(minutes: int, top: int, limit: int, event_top: int) -> dict[str, Any]:
    snapshot = gather_mission_control(
        minutes=max(1, minutes),
        top=max(1, top),
        limit=max(1, limit),
        event_top=max(1, event_top),
    )
    events = _recent_events(_load_events(max(1, limit)), minutes=max(1, minutes))
    control = dict(snapshot.get("control") or {})
    timeline = dict(snapshot.get("timeline") or {})
    pulse = dict(timeline.get("pulse") or {})
    focus = dict(timeline.get("focus") or {})
    return {
        "generated_at": snapshot.get("generated_at") or datetime.now(timezone.utc).isoformat(),
        "minutes": max(1, minutes),
        "top": max(1, top),
        "limit": max(1, limit),
        "event_top": max(1, event_top),
        "queue_rows": list(control.get("queue_rows") or []),
        "focus_rows": list(focus.get("rows") or []),
        "current_timeline_items": list(pulse.get("top_current_items") or []),
        "current_items_count": int(pulse.get("current_items_count") or 0),
        "events": events[-max(1, event_top) :],
    }


def render_mission_control_pulse(snapshot: dict[str, Any]) -> None:
    queue_rows = list(snapshot.get("queue_rows") or [])
    focus_rows = list(snapshot.get("focus_rows") or [])
    current_timeline_items = list(snapshot.get("current_timeline_items") or [])
    events = list(snapshot.get("events") or [])
    top = max(1, int(snapshot.get("top") or 1))

    print("Operator mission-control pulse")
    print(f"Window: last {int(snapshot.get('minutes') or 0)}m")
    print()

    print("Headline")
    print(
        f"  queue={len(queue_rows)} "
        f"timeline_items={int(snapshot.get('current_items_count') or 0)} "
        f"focus_rows={len(focus_rows)} "
        f"events={len(events)}"
    )
    print()

    print("Highest-signal queue names")
    shown = 0
    seen: set[str] = set()
    for row in queue_rows:
        ticker = str(row.get("ticker") or "")
        if not ticker or ticker in seen:
            continue
        seen.add(ticker)
        candidate = row.get("candidate") or {}
        print(
            f"  {ticker} side={str(candidate.get('trade_side') or 'yes').upper()} "
            f"edge={_safe_float(candidate.get('edge_bps')):+.0f}bps "
            f"conf={_safe_float(candidate.get('confidence')):.2f} "
            f"queue_score={_safe_float(row.get('queue_score')):+.1f}"
        )
        shown += 1
        if shown >= top:
            break
    if shown == 0:
        print("  none")
    print()

    print("Strongest timeline-backed names")
    if not focus_rows:
        print("  none")
    else:
        for row in focus_rows[:top]:
            print(
                f"  {row.get('ticker','')} focus={_safe_float(row.get('focus_score')):.1f} "
                f"attn={_safe_float(row.get('attention_score')):.1f} "
                f"distance={_safe_float(row.get('promotion_distance')):.1f}"
            )
    print()

    print("Strongest current timeline items")
    if not current_timeline_items:
        print("  none")
    else:
        for row in current_timeline_items[:top]:
            print(f"  [{row.get('_feed','')}] {row.get('_summary','')}")
    print()

    print("Recent mission-control changes")
    if not events:
        print("  none")
    else:
        for row in events:
            print(
                f"  {row.get('recorded_at','')} section={row.get('section','')} "
                f"type={row.get('change_type','')} item={row.get('item','')}"
            )
    return None


def main() -> int:
    args = build_parser().parse_args()
    snapshot = gather_mission_control_pulse(
        minutes=args.minutes,
        top=args.top,
        limit=args.limit,
        event_top=args.event_top,
    )
    render_mission_control_pulse(snapshot)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
