#!/usr/bin/env python3
from __future__ import annotations

import argparse
from typing import Any

from operator_handoff import gather_handoff


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Compact pulse view for operator handoff.")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--top", type=int, default=5, help="Rows to show per section")
    parser.add_argument("--limit", type=int, default=500, help="Max rows/events to load per feed")
    parser.add_argument("--event-top", type=int, default=6, help="Recent event rows to show")
    return parser


def gather_handoff_pulse(*, minutes: int, top: int, limit: int, event_top: int) -> dict[str, Any]:
    snapshot = gather_handoff(
        minutes=max(1, minutes),
        top=max(1, top),
        limit=max(1, limit),
        event_top=max(1, event_top),
    )
    pulse = dict(snapshot.get("pulse") or {})
    next_actions = dict(snapshot.get("next_actions") or {})
    return {
        "generated_at": snapshot.get("generated_at"),
        "minutes": max(1, minutes),
        "top": max(1, top),
        "queue_rows": list(pulse.get("queue_rows") or []),
        "focus_rows": list(pulse.get("focus_rows") or []),
        "timeline_rows": list(pulse.get("current_timeline_items") or []),
        "timeline_items_count": int(pulse.get("current_items_count") or 0),
        "actions": list(next_actions.get("actions") or []),
        "mission_events": list(snapshot.get("mission_events") or []),
        "pulse_events": list(snapshot.get("pulse_events") or []),
    }


def render_handoff_pulse(snapshot: dict[str, Any]) -> None:
    top = max(1, int(snapshot.get("top") or 1))
    queue_rows = list(snapshot.get("queue_rows") or [])
    focus_rows = list(snapshot.get("focus_rows") or [])
    timeline_rows = list(snapshot.get("timeline_rows") or [])
    actions = list(snapshot.get("actions") or [])
    mission_events = list(snapshot.get("mission_events") or [])
    pulse_events = list(snapshot.get("pulse_events") or [])

    print("Operator handoff pulse")
    print(f"Window: last {int(snapshot.get('minutes') or 0)}m")
    print()

    print("Headline")
    print(
        f"  queue={len(queue_rows)} "
        f"timeline_items={int(snapshot.get('timeline_items_count') or 0)} "
        f"focus_rows={len(focus_rows)} "
        f"actions={len(actions)} "
        f"recent_changes={len(mission_events) + len(pulse_events)}"
    )
    print()

    print("Immediate priorities")
    if not actions:
        print("  none")
    else:
        for index, action in enumerate(actions[:top], start=1):
            print(f"  {index}. {action}")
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

    print("Recent handoff changes")
    combined_events: list[tuple[str, dict[str, Any]]] = []
    for row in mission_events:
        combined_events.append(("mission", row))
    for row in pulse_events:
        combined_events.append(("pulse", row))
    combined_events.sort(key=lambda item: str(item[1].get("recorded_at") or ""))
    if not combined_events:
        print("  none")
    else:
        for label, row in combined_events[-top:]:
            print(
                f"  {label}: {row.get('recorded_at','')} section={row.get('section','')} "
                f"type={row.get('change_type','')} item={row.get('item','')}"
            )
    print()

    print("Strongest current timeline items")
    if not timeline_rows:
        print("  none")
    else:
        for row in timeline_rows[:top]:
            print(f"  [{row.get('_feed','')}] {row.get('_summary','')}")


def main() -> int:
    args = build_parser().parse_args()
    snapshot = gather_handoff_pulse(
        minutes=args.minutes,
        top=args.top,
        limit=args.limit,
        event_top=args.event_top,
    )
    render_handoff_pulse(snapshot)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
