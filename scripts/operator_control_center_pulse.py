#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from operator_control_center import gather_control_center
from kalshi_bot.config import settings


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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Compact pulse view for the unified operator control center.")
    parser.add_argument("--top", type=int, default=5, help="Rows to inspect in current state")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--limit", type=int, default=500, help="Max alert rows and events to load")
    parser.add_argument("--event-top", type=int, default=8, help="Recent events to show")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    snapshot = gather_control_center(top=max(1, args.top), minutes=max(1, args.minutes), limit=max(1, args.limit))
    events = _recent_events(_load_events(max(1, args.limit)), minutes=max(1, args.minutes))

    queue_rows = list(snapshot.get("queue_rows") or [])
    promotion_rows = list(snapshot.get("promotion_rows") or [])
    attention_rows = list(snapshot.get("attention_rows") or [])
    trend_rows = list(snapshot.get("trend_rows") or [])
    overlap = list(snapshot.get("overlap") or [])

    print("Operator control-center pulse")
    print(f"Window: last {max(1, args.minutes)}m")
    print()

    print("Headline")
    print(
        f"  queue={len(queue_rows)} "
        f"closest_live_capable={len(promotion_rows)} "
        f"attention={len(attention_rows)} "
        f"trends={len(trend_rows)} "
        f"overlap={len(overlap)}"
    )
    print()

    print("Highest-signal names")
    shown = 0
    seen: set[str] = set()
    for row in queue_rows:
        ticker = str(row.get("ticker") or "")
        if not ticker or ticker in seen:
            continue
        seen.add(ticker)
        candidate = row.get("candidate") or {}
        print(
            f"  {ticker} side={str(candidate.get('trade_side','yes')).upper()} "
            f"edge={_safe_float(candidate.get('edge_bps')):+.0f}bps "
            f"conf={_safe_float(candidate.get('confidence')):.2f} "
            f"queue_score={_safe_float(row.get('queue_score')):+.1f}"
        )
        shown += 1
        if shown >= max(1, args.top):
            break
    if shown == 0:
        print("  none")
    print()

    print("Recent control-center changes")
    if not events:
        print("  none")
    else:
        for row in events[-max(1, args.event_top) :]:
            print(
                f"  {row.get('recorded_at','')} section={row.get('section','')} "
                f"type={row.get('change_type','')} item={row.get('item','')}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
