#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from kalshi_bot.config import settings
from operator_mission_control_pulse import gather_mission_control_pulse
from operator_next_actions import gather_next_actions


def _parse_recorded_at(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _load_jsonl(path, limit: int) -> list[dict[str, Any]]:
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


def _recent_rows(rows: list[dict[str, Any]], minutes: int) -> list[dict[str, Any]]:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    filtered: list[dict[str, Any]] = []
    for row in rows:
        recorded_at = _parse_recorded_at(str(row.get("recorded_at") or ""))
        if recorded_at is None or recorded_at < cutoff:
            continue
        filtered.append(row)
    return filtered


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Concise operator handoff across pulse, next actions, and recent changes.")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--top", type=int, default=5, help="Rows to show per section")
    parser.add_argument("--limit", type=int, default=500, help="Max rows/events to load per feed")
    parser.add_argument("--event-top", type=int, default=6, help="Recent event rows to show")
    return parser


def gather_handoff(*, minutes: int, top: int, limit: int, event_top: int) -> dict[str, Any]:
    minutes = max(1, minutes)
    top = max(1, top)
    limit = max(1, limit)
    event_top = max(1, event_top)
    pulse = gather_mission_control_pulse(minutes=minutes, top=top, limit=limit, event_top=event_top)
    next_actions = gather_next_actions(minutes=minutes, top=top, limit=limit)
    mission_events = _recent_rows(_load_jsonl(settings.operator_mission_control_log_file, limit), minutes)
    pulse_events = _recent_rows(_load_jsonl(settings.operator_mission_control_pulse_log_file, limit), minutes)
    return {
        "generated_at": pulse.get("generated_at") or next_actions.get("generated_at"),
        "minutes": minutes,
        "top": top,
        "event_top": event_top,
        "pulse": pulse,
        "next_actions": next_actions,
        "mission_events": mission_events[-event_top:],
        "pulse_events": pulse_events[-event_top:],
    }


def render_handoff(snapshot: dict[str, Any]) -> None:
    minutes = int(snapshot.get("minutes") or 0)
    top = int(snapshot.get("top") or 0)
    pulse = dict(snapshot.get("pulse") or {})
    next_actions = dict(snapshot.get("next_actions") or {})
    mission_events = list(snapshot.get("mission_events") or [])
    pulse_events = list(snapshot.get("pulse_events") or [])

    queue_rows = list(pulse.get("queue_rows") or [])
    focus_rows = list(pulse.get("focus_rows") or [])
    timeline_rows = list(pulse.get("current_timeline_items") or [])
    actions = list(next_actions.get("actions") or [])

    print("Operator handoff")
    print(f"Window: last {minutes}m")
    print()

    print("Headline")
    print(
        f"  queue={len(queue_rows)} "
        f"timeline_items={int(pulse.get('current_items_count') or 0)} "
        f"focus_rows={len(focus_rows)} "
        f"mission_events={len(mission_events)} "
        f"pulse_events={len(pulse_events)}"
    )
    print()

    print("Immediate priorities")
    if not actions:
        print("  none")
    else:
        for index, action in enumerate(actions[:top], start=1):
            print(f"  {index}. {action}")
    print()

    print("Best queue names")
    if not queue_rows:
        print("  none")
    else:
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
                f"edge={float(candidate.get('edge_bps') or 0.0):+.0f}bps "
                f"conf={float(candidate.get('confidence') or 0.0):.2f}"
            )
            shown += 1
            if shown >= top:
                break
    print()

    print("Best timeline-backed names")
    if not focus_rows:
        print("  none")
    else:
        for row in focus_rows[:top]:
            print(
                f"  {row.get('ticker','')} focus={float(row.get('focus_score') or 0.0):.1f} "
                f"attn={float(row.get('attention_score') or 0.0):.1f} "
                f"distance={float(row.get('promotion_distance') or 0.0):.1f}"
            )
    print()

    print("Recent changes")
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
                f"  {label}: {row.get('recorded_at','')} "
                f"{row.get('section','')} {row.get('change_type','')} {row.get('item','')}"
            )
    print()

    print("Strongest timeline items")
    if not timeline_rows:
        print("  none")
    else:
        for row in timeline_rows[:top]:
            print(f"  [{row.get('_feed','')}] {row.get('_summary','')}")


def main() -> int:
    args = build_parser().parse_args()
    snapshot = gather_handoff(minutes=args.minutes, top=args.top, limit=args.limit, event_top=args.event_top)
    render_handoff(snapshot)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
