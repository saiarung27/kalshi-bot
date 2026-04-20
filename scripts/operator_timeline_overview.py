#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from kalshi_bot.config import settings
from operator_timeline_focus import gather_timeline_focus
from operator_timeline_pulse import gather_timeline_pulse


def _parse_recorded_at(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _load_jsonl(path: Any, limit: int) -> list[dict[str, Any]]:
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
    parser = argparse.ArgumentParser(description="Combined overview of the operator timeline layers.")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--limit", type=int, default=500, help="Max rows/events to load per feed")
    parser.add_argument("--top", type=int, default=8, help="Rows to show per section")
    parser.add_argument("--event-top", type=int, default=8, help="Recent event rows to show")
    return parser


def gather_timeline_overview(minutes: int, limit: int, top: int, event_top: int) -> dict[str, Any]:
    pulse = gather_timeline_pulse(
        minutes=max(1, minutes),
        limit=max(1, limit),
        top=max(1, top),
        event_top=max(1, event_top),
        feed="all",
        ticker="",
    )
    focus = gather_timeline_focus(minutes=max(1, minutes), limit=max(1, limit), top=max(1, top))
    timeline_events = _recent_rows(_load_jsonl(settings.operator_timeline_log_file, max(1, limit)), minutes=max(1, minutes))
    focus_events = _recent_rows(_load_jsonl(settings.operator_timeline_focus_log_file, max(1, limit)), minutes=max(1, minutes))
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "minutes": max(1, minutes),
        "top": max(1, top),
        "event_top": max(1, event_top),
        "pulse": pulse,
        "focus": focus,
        "timeline_events": timeline_events[-max(1, event_top) :],
        "focus_events": focus_events[-max(1, event_top) :],
    }


def render_timeline_overview(snapshot: dict[str, Any]) -> None:
    minutes = int(snapshot.get("minutes") or 0)
    top = int(snapshot.get("top") or 0)
    pulse = dict(snapshot.get("pulse") or {})
    focus = dict(snapshot.get("focus") or {})
    timeline_events = list(snapshot.get("timeline_events") or [])
    focus_events = list(snapshot.get("focus_events") or [])

    print("Operator timeline overview")
    print(f"Window: last {minutes}m")
    print()

    print("Headline")
    print(
        f"  current_items={int(pulse.get('current_items_count') or 0)} "
        f"feeds={int(pulse.get('feeds_count') or 0)} "
        f"timeline_events={int(pulse.get('timeline_events_count') or 0)} "
        f"focus_rows={len(focus.get('rows') or [])}"
    )
    print()

    print("Top current timeline items")
    current_items = list(pulse.get("top_current_items") or [])
    if not current_items:
        print("  none")
    else:
        for row in current_items[:top]:
            print(f"  [{row.get('_feed','')}] {row.get('_summary','')}")
    print()

    print("Top focused tickers")
    focus_rows = list(focus.get("rows") or [])
    if not focus_rows:
        print("  none")
    else:
        for row in focus_rows[:top]:
            blockers = ",".join(sorted(row.get("blockers") or [])[:2]) or "none"
            print(
                f"  {row.get('ticker','')} focus={float(row.get('focus_score') or 0.0):.1f} "
                f"feeds={','.join(sorted(row.get('feeds') or [])) or 'none'} "
                f"attn={float(row.get('attention_score') or 0.0):.1f} "
                f"distance={float(row.get('promotion_distance') or 999.0):.1f} "
                f"blockers={blockers}"
            )
    print()

    print("Recent timeline events")
    if not timeline_events:
        print("  none")
    else:
        for row in timeline_events:
            print(
                f"  {row.get('recorded_at','')} section={row.get('section','')} "
                f"type={row.get('change_type','')} item={row.get('item','')}"
            )
    print()

    print("Recent focus events")
    if not focus_events:
        print("  none")
    else:
        for row in focus_events:
            print(
                f"  {row.get('recorded_at','')} section={row.get('section','')} "
                f"type={row.get('change_type','')} item={row.get('item','')}"
            )


def main() -> int:
    args = build_parser().parse_args()
    snapshot = gather_timeline_overview(minutes=args.minutes, limit=args.limit, top=args.top, event_top=args.event_top)
    render_timeline_overview(snapshot)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
