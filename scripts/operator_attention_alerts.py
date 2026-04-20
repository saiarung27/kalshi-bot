#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from typing import Any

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


def _load_alerts(limit: int) -> list[dict[str, Any]]:
    path = settings.operator_attention_alert_log_file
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


def _recent_alerts(rows: list[dict[str, Any]], minutes: int) -> list[dict[str, Any]]:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    filtered: list[dict[str, Any]] = []
    for row in rows:
        recorded_at = _parse_recorded_at(str(row.get("recorded_at") or ""))
        if recorded_at is None or recorded_at < cutoff:
            continue
        filtered.append(row)
    return filtered


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Review recent operator attention alerts.")
    parser.add_argument("--limit", type=int, default=500, help="Max alerts to load from disk")
    parser.add_argument("--minutes", type=int, default=120, help="Only show alerts from the recent window")
    parser.add_argument("--top", type=int, default=8, help="Rows to show per section")
    parser.add_argument("--ticker", default="", help="Optional ticker filter")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    alerts = _recent_alerts(_load_alerts(max(1, args.limit)), minutes=max(1, args.minutes))
    ticker_filter = str(args.ticker or "").strip()
    if ticker_filter:
        alerts = [row for row in alerts if str(row.get("ticker") or "") == ticker_filter]

    print("Operator attention alerts")
    print(f"Window: last {max(1, args.minutes)}m")
    if ticker_filter:
        print(f"Ticker: {ticker_filter}")
    print(f"Loaded: {len(alerts)}")
    print()

    if not alerts:
        print("No attention alerts in the selected window.")
        return 0

    strongest = sorted(
        alerts,
        key=lambda row: (
            -_safe_float(row.get("attention_score")),
            str(row.get("recorded_at") or ""),
        ),
    )[: max(1, args.top)]
    print("Strongest alerts")
    for row in strongest:
        print(
            f"  {row.get('recorded_at','')} {row.get('ticker','')} side={str(row.get('side') or 'yes').upper()} "
            f"score={_safe_float(row.get('attention_score')):.1f} "
            f"edge={_safe_float(row.get('edge_bps')):+.0f}bps "
            f"conf={_safe_float(row.get('confidence')):.2f} "
            f"tradeable={'yes' if row.get('tradeable_now') else 'no'} "
            f"reasons={','.join(row.get('reasons') or [])}"
        )
    print()

    by_ticker: dict[str, dict[str, Any]] = {}
    blocker_counts: dict[str, int] = {}
    for row in alerts:
        ticker = str(row.get("ticker") or "")
        if ticker:
            summary = by_ticker.setdefault(
                ticker,
                {
                    "count": 0,
                    "best_score": 0.0,
                    "best_confidence": 0.0,
                    "tradeable_hits": 0,
                    "reasons": set(),
                },
            )
            summary["count"] += 1
            summary["best_score"] = max(summary["best_score"], _safe_float(row.get("attention_score")))
            summary["best_confidence"] = max(summary["best_confidence"], _safe_float(row.get("confidence")))
            summary["tradeable_hits"] += 1 if row.get("tradeable_now") else 0
            for reason in row.get("reasons") or []:
                summary["reasons"].add(str(reason))
        for blocker in row.get("blockers") or []:
            blocker_counts[str(blocker)] = blocker_counts.get(str(blocker), 0) + 1

    frequent = sorted(
        by_ticker.items(),
        key=lambda item: (
            -int(item[1].get("count", 0)),
            -_safe_float(item[1].get("best_score")),
        ),
    )[: max(1, args.top)]
    print("Most frequent tickers")
    for ticker, summary in frequent:
        reasons = sorted(summary.get("reasons") or [])
        print(
            f"  {ticker} alerts={int(summary.get('count', 0))} "
            f"best_score={_safe_float(summary.get('best_score')):.1f} "
            f"best_conf={_safe_float(summary.get('best_confidence')):.2f} "
            f"tradeable_hits={int(summary.get('tradeable_hits', 0))} "
            f"reasons={','.join(reasons[:3])}"
        )
    print()

    print("Common blockers")
    if not blocker_counts:
        print("  none")
    else:
        for blocker, count in sorted(blocker_counts.items(), key=lambda item: (-item[1], item[0]))[: max(1, args.top)]:
            print(f"  {blocker}={count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
