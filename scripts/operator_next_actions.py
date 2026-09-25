#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from repo_bootstrap import bootstrap_repo_python

bootstrap_repo_python(Path(__file__).resolve().parents[1])

from operator_brief import gather_brief


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Recommend the next operator actions from the current live-readiness state.")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--top", type=int, default=5, help="Rows to inspect")
    parser.add_argument("--limit", type=int, default=500, help="Max durable-feed rows to load")
    return parser


def gather_next_actions(*, minutes: int, top: int, limit: int) -> dict[str, Any]:
    minutes = max(1, minutes)
    top = max(1, top)
    limit = max(1, limit)
    snapshot = gather_brief(minutes=minutes, top=top, limit=limit)
    queue_rows = list(snapshot.get("queue_rows") or [])
    attention_rows = list(snapshot.get("attention_rows") or [])
    trend_rows = list(snapshot.get("trend_rows") or [])
    promotion_rows = list(snapshot.get("promotion_rows") or [])
    live_trades = dict((snapshot.get("live_trades") or {}))
    dashboard_events = list(snapshot.get("dashboard_events") or [])

    actions: list[str] = []

    readiness_events = [
        row for row in dashboard_events if str(row.get("section") or "") == "readiness"
    ]
    latest_readiness = readiness_events[-1] if readiness_events else {}
    readiness_blockers = list(latest_readiness.get("blockers") or [])
    reconcile_mismatches = int(latest_readiness.get("reconcile_mismatch_count") or 0)
    kill_switch_enabled = bool(latest_readiness.get("kill_switch_enabled"))

    if readiness_blockers:
        actions.append(
            "Re-enable live queue only after blockers clear: "
            + ", ".join(readiness_blockers)
        )

    if kill_switch_enabled:
        actions.append(
            "Inspect live kill switch state: python scripts/live_kill_switch.py --with-account"
        )
    if reconcile_mismatches > 0 or "reconcile" in readiness_blockers:
        actions.append("Repair order-state drift: python scripts/reconcile_orders.py")
        actions.append("Refresh position ledger: python scripts/refresh_positions.py")
    if any(name in readiness_blockers for name in ("open_positions", "open_orders", "ticker_exposure", "total_exposure")):
        actions.append(
            "Review current live risk caps and account state: python scripts/live_kill_switch.py --with-account"
        )
    if "order_rate" in readiness_blockers:
        actions.append("Pause new live orders until the hourly order-rate cap resets, then re-run: python scripts/live_readiness_check.py")
    if any(name in readiness_blockers for name in ("min_balance", "daily_loss_cap", "planned_order_notional")):
        actions.append("Re-run readiness before any live preview: python scripts/live_readiness_check.py")
    if int(live_trades.get("pending_exit_trades") or 0) > 0:
        actions.append("Watch pending live exits before adding exposure: python scripts/operator_dashboard.py --top 5")
    elif int(live_trades.get("open_trades") or 0) > 0:
        actions.append("Review open live trade marks and exit thresholds: python scripts/operator_pulse.py --minutes 60")

    tradeable_promotion = [
        row for row in promotion_rows if bool((row.get("promotion") or {}).get("live_capable_now")) or bool(row.get("tradeable_now"))
    ]
    if tradeable_promotion:
        row = tradeable_promotion[0]
        actions.append(f"Review live-capable candidate first: {row.get('ticker','')}")
        if not readiness_blockers:
            actions.append("Autonomous live loop is eligible to start: python main.py live")

    high_attention = sorted(
        attention_rows,
        key=lambda row: (-_safe_float(row.get("attention_score")), str(row.get("recorded_at") or "")),
    )
    if high_attention:
        row = high_attention[0]
        if not row.get("tradeable_now"):
            actions.append(
                f"Monitor top attention name for tradeability: {row.get('ticker','')} "
                f"(score={_safe_float(row.get('attention_score')):.1f})"
            )

    if trend_rows:
        strongest_trend = sorted(
            trend_rows,
            key=lambda row: (-abs(_safe_float(row.get("attention_score_delta"))), str(row.get("recorded_at") or "")),
        )[0]
        actions.append(
            f"Check trend-driven move: {strongest_trend.get('ticker','')} "
            f"{strongest_trend.get('direction','')} {(_safe_float(strongest_trend.get('attention_score_delta'))):+.1f}"
        )

    closest = sorted(
        promotion_rows,
        key=lambda row: (
            _safe_float((row.get("promotion") or {}).get("distance", 999.0)),
            -_safe_float(((row.get("candidate") or {}).get("confidence"))),
        ),
    )
    if closest:
        row = closest[0]
        blockers = ",".join((row.get("promotion") or {}).get("blockers") or [])
        actions.append(f"Focus on promotion blockers for {row.get('ticker','')}: {blockers or 'none'}")

    if queue_rows:
        best_queue = queue_rows[0]
        candidate = best_queue.get("candidate") or {}
        if _safe_float(candidate.get("edge_bps")) > 100:
            actions.append(
                f"Keep top queue leader on watch: {best_queue.get('ticker','')} "
                f"(edge={_safe_float(candidate.get('edge_bps')):+.0f}bps)"
            )

    if not actions:
        actions.append("No immediate operator action suggested from current state.")

    deduped: list[str] = []
    for action in actions:
        if action not in deduped:
            deduped.append(action)
    return {
        "generated_at": snapshot.get("generated_at"),
        "minutes": minutes,
        "top": top,
        "limit": limit,
        "actions": deduped[:top],
    }


def render_next_actions(snapshot: dict[str, Any]) -> None:
    minutes = int(snapshot.get("minutes", 240) or 240)
    actions = list(snapshot.get("actions") or [])
    print("Operator next actions")
    print(f"Window: last {minutes}m")
    print()
    for index, action in enumerate(actions, start=1):
        print(f"{index}. {action}")


def main() -> int:
    args = build_parser().parse_args()
    render_next_actions(gather_next_actions(minutes=args.minutes, top=args.top, limit=args.limit))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
