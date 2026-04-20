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


def _load_jsonl(path: str, limit: int) -> list[dict[str, Any]]:
    file_path = settings.operator_attention_alert_log_file if path == "attention" else settings.operator_attention_trend_log_file
    if not file_path.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        with file_path.open("r", encoding="utf-8") as fh:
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
    parser = argparse.ArgumentParser(description="Combined overview of current attention alerts and trend alerts.")
    parser.add_argument("--limit", type=int, default=500, help="Max rows to load per log")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--top", type=int, default=8, help="Rows to show per section")
    return parser


def gather_overview(*, limit: int, minutes: int, top: int) -> dict[str, Any]:
    attention = _recent_rows(_load_jsonl("attention", max(1, limit)), minutes=max(1, minutes))
    trends = _recent_rows(_load_jsonl("trend", max(1, limit)), minutes=max(1, minutes))
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "minutes": max(1, minutes),
        "top": max(1, top),
        "attention": attention,
        "trends": trends,
    }


def render_overview(snapshot: dict[str, Any]) -> None:
    attention = list(snapshot.get("attention") or [])
    trends = list(snapshot.get("trends") or [])
    top = int(snapshot.get("top", 8) or 8)
    minutes = int(snapshot.get("minutes", 240) or 240)

    print("Operator attention overview")
    print(f"Window: last {minutes}m")
    print(f"Attention alerts: {len(attention)}")
    print(f"Trend alerts: {len(trends)}")
    print()

    print("Top attention alerts")
    if not attention:
        print("  none")
    else:
        strongest = sorted(
            attention,
            key=lambda row: (-_safe_float(row.get("attention_score")), str(row.get("recorded_at") or "")),
        )[:top]
        for row in strongest:
            print(
                f"  {row.get('ticker','')} side={str(row.get('side') or 'yes').upper()} "
                f"score={_safe_float(row.get('attention_score')):.1f} "
                f"edge={_safe_float(row.get('edge_bps')):+.0f}bps "
                f"conf={_safe_float(row.get('confidence')):.2f} "
                f"tradeable={'yes' if row.get('tradeable_now') else 'no'}"
            )
    print()

    print("Top trend alerts")
    if not trends:
        print("  none")
    else:
        strongest_trends = sorted(
            trends,
            key=lambda row: (-abs(_safe_float(row.get("attention_score_delta"))), str(row.get("recorded_at") or "")),
        )[:top]
        for row in strongest_trends:
            print(
                f"  {row.get('ticker','')} side={str(row.get('side') or 'yes').upper()} "
                f"direction={row.get('direction','')} "
                f"delta={_safe_float(row.get('attention_score_delta')):+.1f} "
                f"first={_safe_float(row.get('first_score')):.1f} "
                f"last={_safe_float(row.get('last_score')):.1f}"
            )
    print()

    print("Names appearing in both")
    attention_tickers = {str(row.get("ticker") or "") for row in attention if str(row.get("ticker") or "")}
    trend_tickers = {str(row.get("ticker") or "") for row in trends if str(row.get("ticker") or "")}
    overlap = sorted(attention_tickers & trend_tickers)
    if not overlap:
        print("  none")
    else:
        for ticker in overlap[:top]:
            print(f"  {ticker}")


def main() -> int:
    args = build_parser().parse_args()
    render_overview(gather_overview(limit=args.limit, minutes=args.minutes, top=args.top))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
