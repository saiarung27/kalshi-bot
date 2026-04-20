#!/usr/bin/env python3
from __future__ import annotations

import argparse
from typing import Any

from operator_attention_overview import gather_overview
from operator_dashboard import gather_dashboard


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Unified operator control center for queue, promotion, attention, and trend state.")
    parser.add_argument("--top", type=int, default=5, help="Rows to show per section")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--limit", type=int, default=500, help="Max alert rows to load per overview log")
    return parser


def gather_control_center(*, top: int, minutes: int, limit: int) -> dict[str, Any]:
    dashboard = gather_dashboard(top=max(1, top), minutes=max(1, minutes))
    overview = gather_overview(limit=max(1, limit), minutes=max(1, minutes), top=max(1, top))
    queue_rows = list(dashboard.get("queue_rows") or [])
    watch_rows = list(dashboard.get("watch_rows") or [])
    promotion_rows = list(dashboard.get("promotion_rows") or [])
    attention_rows = list(overview.get("attention") or [])
    trend_rows = list(overview.get("trends") or [])
    attention_tickers = {str(row.get("ticker") or "") for row in attention_rows if str(row.get("ticker") or "")}
    trend_tickers = {str(row.get("ticker") or "") for row in trend_rows if str(row.get("ticker") or "")}
    overlap = sorted(attention_tickers & trend_tickers)
    return {
        "generated_at": dashboard.get("generated_at") or overview.get("generated_at"),
        "minutes": max(1, minutes),
        "top": max(1, top),
        "limit": max(1, limit),
        "queue_rows": queue_rows,
        "watch_rows": watch_rows,
        "promotion_rows": promotion_rows,
        "attention_rows": attention_rows,
        "trend_rows": trend_rows,
        "overlap": overlap,
    }


def render_control_center(snapshot: dict[str, Any]) -> None:
    queue_rows = list(snapshot.get("queue_rows") or [])
    watch_rows = list(snapshot.get("watch_rows") or [])
    promotion_rows = list(snapshot.get("promotion_rows") or [])
    attention_rows = list(snapshot.get("attention_rows") or [])
    trend_rows = list(snapshot.get("trend_rows") or [])
    overlap = list(snapshot.get("overlap") or [])
    top = int(snapshot.get("top", 5) or 5)
    minutes = int(snapshot.get("minutes", 240) or 240)

    print("Operator control center")
    print(f"Window: last {minutes}m")
    print()

    print("Headline")
    print(
        f"  queue={len(queue_rows)} "
        f"promotion_watch={len(watch_rows)} "
        f"closest_live_capable={len(promotion_rows)} "
        f"attention_alerts={len(attention_rows)} "
        f"trend_alerts={len(trend_rows)} "
        f"overlap={len(overlap)}"
    )
    print()

    print("Top queue")
    if not queue_rows:
        print("  none")
    else:
        for row in queue_rows[:top]:
            candidate = row.get("candidate") or {}
            print(
                f"  {row.get('ticker','')} side={str(candidate.get('trade_side','yes')).upper()} "
                f"edge={_safe_float(candidate.get('edge_bps')):+.0f}bps "
                f"conf={_safe_float(candidate.get('confidence')):.2f} "
                f"queue_score={_safe_float(row.get('queue_score')):+.1f}"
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
                f"  {row.get('ticker','')} side={str(candidate.get('trade_side','yes')).upper()} "
                f"distance={_safe_float(promotion.get('distance')):.2f} "
                f"tradeable={'yes' if row.get('tradeable_now') else 'no'} "
                f"blockers={','.join(promotion.get('blockers') or [])}"
            )
    print()

    print("Top attention")
    if not attention_rows:
        print("  none")
    else:
        strongest_attention = sorted(
            attention_rows,
            key=lambda row: (-_safe_float(row.get("attention_score")), str(row.get("recorded_at") or "")),
        )[:top]
        for row in strongest_attention:
            print(
                f"  {row.get('ticker','')} side={str(row.get('side') or 'yes').upper()} "
                f"score={_safe_float(row.get('attention_score')):.1f} "
                f"edge={_safe_float(row.get('edge_bps')):+.0f}bps "
                f"conf={_safe_float(row.get('confidence')):.2f}"
            )
    print()

    print("Top trends")
    if not trend_rows:
        print("  none")
    else:
        strongest_trends = sorted(
            trend_rows,
            key=lambda row: (-abs(_safe_float(row.get("attention_score_delta"))), str(row.get("recorded_at") or "")),
        )[:top]
        for row in strongest_trends:
            print(
                f"  {row.get('ticker','')} side={str(row.get('side') or 'yes').upper()} "
                f"direction={row.get('direction','')} "
                f"delta={_safe_float(row.get('attention_score_delta')):+.1f}"
            )
    print()

    print("Shared names")
    if not overlap:
        print("  none")
    else:
        for ticker in overlap[:top]:
            print(f"  {ticker}")


def main() -> int:
    args = build_parser().parse_args()
    render_control_center(gather_control_center(top=args.top, minutes=args.minutes, limit=args.limit))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
