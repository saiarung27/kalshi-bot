#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from operator_control_center import gather_control_center
from kalshi_bot.config import settings


def _parse_recorded_at(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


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
    parser = argparse.ArgumentParser(description="Top-level operator brief across current state and recent durable feeds.")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--top", type=int, default=5, help="Rows to show in each section")
    parser.add_argument("--limit", type=int, default=500, help="Max rows to load from each durable feed")
    return parser


def gather_brief(*, minutes: int, top: int, limit: int) -> dict[str, Any]:
    minutes = max(1, minutes)
    top = max(1, top)
    limit = max(1, limit)
    snapshot = gather_control_center(top=top, minutes=minutes, limit=limit)
    dashboard_events = _recent_rows(_load_jsonl(settings.operator_dashboard_event_log_file, limit), minutes)
    attention_events = _recent_rows(_load_jsonl(settings.operator_attention_alert_log_file, limit), minutes)
    control_events = _recent_rows(_load_jsonl(settings.operator_control_center_log_file, limit), minutes)
    pulse_events = _recent_rows(_load_jsonl(settings.operator_control_center_pulse_log_file, limit), minutes)
    return {
        "generated_at": snapshot.get("generated_at"),
        "minutes": minutes,
        "top": top,
        "limit": limit,
        "live_trades": dict(snapshot.get("live_trades") or {}),
        "queue_rows": list(snapshot.get("queue_rows") or []),
        "attention_rows": list(snapshot.get("attention_rows") or []),
        "trend_rows": list(snapshot.get("trend_rows") or []),
        "promotion_rows": list(snapshot.get("promotion_rows") or []),
        "dashboard_events": dashboard_events,
        "attention_events": attention_events,
        "control_events": control_events,
        "pulse_events": pulse_events,
    }


def render_brief(snapshot: dict[str, Any]) -> None:
    minutes = int(snapshot.get("minutes", 240) or 240)
    top = int(snapshot.get("top", 5) or 5)
    queue_rows = list(snapshot.get("queue_rows") or [])
    attention_rows = list(snapshot.get("attention_rows") or [])
    trend_rows = list(snapshot.get("trend_rows") or [])
    promotion_rows = list(snapshot.get("promotion_rows") or [])
    live_trades = dict(snapshot.get("live_trades") or {})
    dashboard_events = list(snapshot.get("dashboard_events") or [])
    attention_events = list(snapshot.get("attention_events") or [])
    control_events = list(snapshot.get("control_events") or [])
    pulse_events = list(snapshot.get("pulse_events") or [])
    readiness_events = [row for row in dashboard_events if str(row.get("section") or "") == "readiness"]
    latest_readiness = readiness_events[-1] if readiness_events else {}

    print("Operator brief")
    print(f"Window: last {minutes}m")
    print()

    print("Headline")
    print(
        f"  queue={len(queue_rows)} "
        f"closest_live_capable={len(promotion_rows)} "
        f"attention={len(attention_rows)} "
        f"trends={len(trend_rows)} "
        f"dashboard_events={len(dashboard_events)} "
        f"control_events={len(control_events)} "
        f"live_open={int(live_trades.get('open_trades') or 0)}"
    )
    if latest_readiness:
        print(
            f"  readiness_ready={latest_readiness.get('ready_for_live_trading')} "
            f"kill_switch={latest_readiness.get('kill_switch_enabled')} "
            f"orders_last_hour={int(latest_readiness.get('orders_last_hour') or 0)} "
            f"reconcile_mismatches={int(latest_readiness.get('reconcile_mismatch_count') or 0)} "
            f"blockers={','.join(latest_readiness.get('blockers') or []) or 'none'}"
        )
    print()

    print("Queue leaders")
    if not queue_rows:
        print("  none")
    else:
        for row in queue_rows[:top]:
            candidate = row.get("candidate") or {}
            print(
                f"  {row.get('ticker','')} side={str(candidate.get('trade_side','yes')).upper()} "
                f"edge={_safe_float(candidate.get('edge_bps')):+.0f}bps "
                f"conf={_safe_float(candidate.get('confidence')):.2f}"
            )
    print()

    print("Attention leaders")
    if not attention_rows:
        print("  none")
    else:
        strongest_attention = sorted(
            attention_rows,
            key=lambda row: (-_safe_float(row.get("attention_score")), str(row.get("recorded_at") or "")),
        )[:top]
        for row in strongest_attention:
            print(
                f"  {row.get('ticker','')} score={_safe_float(row.get('attention_score')):.1f} "
                f"edge={_safe_float(row.get('edge_bps')):+.0f}bps "
                f"conf={_safe_float(row.get('confidence')):.2f}"
            )
    print()

    print("Recent feed activity")
    feeds = [
        ("dashboard", dashboard_events),
        ("attention", attention_events),
        ("control", control_events),
        ("pulse", pulse_events),
    ]
    for label, rows in feeds:
        if not rows:
            print(f"  {label}: none")
            continue
        latest = rows[-1]
        print(
            f"  {label}: {len(rows)} latest={latest.get('recorded_at','')} "
            f"{latest.get('section','')} {latest.get('change_type','')} {latest.get('item','')}"
        )
    print()

    print("Closest to live-capable")
    if not promotion_rows:
        print("  none")
    else:
        for row in promotion_rows[:top]:
            promotion = row.get("promotion") or {}
            print(
                f"  {row.get('ticker','')} distance={_safe_float(promotion.get('distance')):.2f} "
                f"blockers={','.join(promotion.get('blockers') or [])}"
            )


def main() -> int:
    args = build_parser().parse_args()
    render_brief(gather_brief(minutes=args.minutes, top=args.top, limit=args.limit))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
