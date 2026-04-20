#!/usr/bin/env python3
from __future__ import annotations

import argparse
from typing import Any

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

    actions: list[str] = []

    tradeable_promotion = [
        row for row in promotion_rows if bool((row.get("promotion") or {}).get("live_capable_now")) or bool(row.get("tradeable_now"))
    ]
    if tradeable_promotion:
        row = tradeable_promotion[0]
        actions.append(f"Review live-capable candidate first: {row.get('ticker','')}")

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

    return {
        "generated_at": snapshot.get("generated_at"),
        "minutes": minutes,
        "top": top,
        "limit": limit,
        "actions": actions[:top],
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
