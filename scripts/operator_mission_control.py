#!/usr/bin/env python3
from __future__ import annotations

import argparse
from typing import Any

from operator_control_center import gather_control_center
from operator_timeline_overview import gather_timeline_overview


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Top-level operator mission control across control-center and timeline layers.")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--top", type=int, default=6, help="Rows to show per section")
    parser.add_argument("--limit", type=int, default=500, help="Max rows/events to load per feed")
    parser.add_argument("--event-top", type=int, default=6, help="Recent event rows to show")
    return parser


def gather_mission_control(*, minutes: int, top: int, limit: int, event_top: int) -> dict[str, Any]:
    minutes = max(1, minutes)
    top = max(1, top)
    limit = max(1, limit)
    event_top = max(1, event_top)
    control = gather_control_center(top=top, minutes=minutes, limit=limit)
    timeline = gather_timeline_overview(minutes=minutes, limit=limit, top=top, event_top=event_top)
    return {
        "generated_at": control.get("generated_at") or timeline.get("generated_at"),
        "minutes": minutes,
        "top": top,
        "limit": limit,
        "event_top": event_top,
        "control": control,
        "timeline": timeline,
    }


def render_mission_control(snapshot: dict[str, Any]) -> None:
    minutes = int(snapshot.get("minutes") or 0)
    top = int(snapshot.get("top") or 0)
    control = dict(snapshot.get("control") or {})
    timeline = dict(snapshot.get("timeline") or {})
    pulse = dict(timeline.get("pulse") or {})
    focus = dict(timeline.get("focus") or {})

    queue_rows = list(control.get("queue_rows") or [])
    promotion_rows = list(control.get("promotion_rows") or [])
    attention_rows = list(control.get("attention_rows") or [])
    trend_rows = list(control.get("trend_rows") or [])
    overlap = list(control.get("overlap") or [])
    current_timeline_items = list(pulse.get("top_current_items") or [])
    focus_rows = list(focus.get("rows") or [])
    timeline_events = list(timeline.get("timeline_events") or [])
    focus_events = list(timeline.get("focus_events") or [])

    print("Operator mission control")
    print(f"Window: last {minutes}m")
    print()

    print("Headline")
    print(
        f"  queue={len(queue_rows)} "
        f"closest_live_capable={len(promotion_rows)} "
        f"attention={len(attention_rows)} "
        f"trends={len(trend_rows)} "
        f"timeline_items={int(pulse.get('current_items_count') or 0)} "
        f"focus_rows={len(focus_rows)} "
        f"shared_names={len(overlap)}"
    )
    print()

    print("Best current opportunities")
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

    print("Timeline-backed focus")
    if not focus_rows:
        print("  none")
    else:
        for row in focus_rows[:top]:
            blockers = ",".join(sorted(row.get("blockers") or [])[:2]) or "none"
            print(
                f"  {row.get('ticker','')} focus={_safe_float(row.get('focus_score')):.1f} "
                f"feeds={','.join(sorted(row.get('feeds') or [])) or 'none'} "
                f"attn={_safe_float(row.get('attention_score')):.1f} "
                f"distance={_safe_float(row.get('promotion_distance')):.1f} "
                f"blockers={blockers}"
            )
    print()

    print("Closest to live-capable")
    if not promotion_rows:
        print("  none")
    else:
        for row in promotion_rows[:top]:
            candidate = row.get("candidate") or {}
            promotion = row.get("promotion") or {}
            print(
                f"  {row.get('ticker','')} side={str(candidate.get('trade_side') or 'yes').upper()} "
                f"distance={_safe_float(promotion.get('distance')):.2f} "
                f"tradeable={'yes' if row.get('tradeable_now') else 'no'} "
                f"blockers={','.join((promotion.get('blockers') or [])[:3])}"
            )
    print()

    print("Strongest timeline items")
    if not current_timeline_items:
        print("  none")
    else:
        for row in current_timeline_items[:top]:
            print(f"  [{row.get('_feed','')}] {row.get('_summary','')}")
    print()

    print("Recent timeline activity")
    combined_events: list[tuple[str, dict[str, Any]]] = []
    for row in timeline_events:
        combined_events.append(("timeline", row))
    for row in focus_events:
        combined_events.append(("focus", row))
    combined_events.sort(key=lambda item: str(item[1].get("recorded_at") or ""))
    if not combined_events:
        print("  none")
    else:
        for label, row in combined_events[-top:]:
            print(
                f"  {label}: {row.get('recorded_at','')} "
                f"{row.get('section','')} {row.get('change_type','')} {row.get('item','')}"
            )
    print()

    print("Shared attention/trend names")
    if not overlap:
        print("  none")
    else:
        for ticker in overlap[:top]:
            print(f"  {ticker}")


def main() -> int:
    args = build_parser().parse_args()
    render_mission_control(
        gather_mission_control(
            minutes=args.minutes,
            top=args.top,
            limit=args.limit,
            event_top=args.event_top,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
