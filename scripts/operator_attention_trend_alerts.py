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
    path = settings.operator_attention_trend_log_file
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
    parser = argparse.ArgumentParser(description="Review recent operator attention trend alerts.")
    parser.add_argument("--limit", type=int, default=500, help="Max trend alerts to load from disk")
    parser.add_argument("--minutes", type=int, default=240, help="Only show trend alerts from the recent window")
    parser.add_argument("--top", type=int, default=8, help="Rows to show per section")
    parser.add_argument("--ticker", default="", help="Optional ticker filter")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    alerts = _recent_alerts(_load_alerts(max(1, args.limit)), minutes=max(1, args.minutes))
    ticker_filter = str(args.ticker or "").strip()
    if ticker_filter:
        alerts = [row for row in alerts if str(row.get("ticker") or "") == ticker_filter]

    print("Operator attention trend alerts")
    print(f"Window: last {max(1, args.minutes)}m")
    if ticker_filter:
        print(f"Ticker: {ticker_filter}")
    print(f"Loaded: {len(alerts)}")
    print()

    if not alerts:
        print("No trend alerts in the selected window.")
        return 0

    strongest = sorted(
        alerts,
        key=lambda row: (
            -abs(_safe_float(row.get("attention_score_delta"))),
            str(row.get("recorded_at") or ""),
        ),
    )[: max(1, args.top)]
    print("Largest moves")
    for row in strongest:
        print(
            f"  {row.get('recorded_at','')} {row.get('ticker','')} side={str(row.get('side') or 'yes').upper()} "
            f"direction={row.get('direction','')} delta={_safe_float(row.get('attention_score_delta')):+.1f} "
            f"first={_safe_float(row.get('first_score')):.1f} last={_safe_float(row.get('last_score')):.1f} "
            f"alerts={int(row.get('alert_count', 0) or 0)}"
        )
    print()

    by_direction: dict[str, int] = {}
    by_ticker: dict[str, int] = {}
    for row in alerts:
        direction = str(row.get("direction") or "unknown")
        by_direction[direction] = by_direction.get(direction, 0) + 1
        ticker = str(row.get("ticker") or "")
        if ticker:
            by_ticker[ticker] = by_ticker.get(ticker, 0) + 1

    print("By direction")
    for direction, count in sorted(by_direction.items()):
        print(f"  {direction}={count}")
    print()

    print("Most repeated tickers")
    for ticker, count in sorted(by_ticker.items(), key=lambda item: (-item[1], item[0]))[: max(1, args.top)]:
        print(f"  {ticker} alerts={count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
