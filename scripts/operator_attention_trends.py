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
    parser = argparse.ArgumentParser(description="Review recent attention-alert trends by ticker.")
    parser.add_argument("--limit", type=int, default=1000, help="Max alerts to load from disk")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--top", type=int, default=8, help="Rows to show per section")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    alerts = _recent_alerts(_load_alerts(max(1, args.limit)), minutes=max(1, args.minutes))

    print("Operator attention trends")
    print(f"Window: last {max(1, args.minutes)}m")
    print(f"Loaded: {len(alerts)}")
    print()

    if not alerts:
        print("No attention alerts in the selected window.")
        return 0

    by_ticker: dict[str, dict[str, Any]] = {}
    for row in alerts:
        ticker = str(row.get("ticker") or "")
        if not ticker:
            continue
        recorded_at = _parse_recorded_at(str(row.get("recorded_at") or ""))
        if recorded_at is None:
            continue
        summary = by_ticker.setdefault(
            ticker,
            {
                "count": 0,
                "first_at": recorded_at,
                "last_at": recorded_at,
                "first_score": None,
                "last_score": None,
                "best_score": 0.0,
                "best_confidence": 0.0,
                "tradeable_hits": 0,
                "reasons": set(),
            },
        )
        summary["count"] += 1
        if recorded_at < summary["first_at"]:
            summary["first_at"] = recorded_at
            summary["first_score"] = _safe_float(row.get("attention_score"))
        if recorded_at >= summary["last_at"]:
            summary["last_at"] = recorded_at
            summary["last_score"] = _safe_float(row.get("attention_score"))
        if summary["first_score"] is None:
            summary["first_score"] = _safe_float(row.get("attention_score"))
        summary["best_score"] = max(summary["best_score"], _safe_float(row.get("attention_score")))
        summary["best_confidence"] = max(summary["best_confidence"], _safe_float(row.get("confidence")))
        summary["tradeable_hits"] += 1 if row.get("tradeable_now") else 0
        for reason in row.get("reasons") or []:
            summary["reasons"].add(str(reason))

    trend_rows: list[dict[str, Any]] = []
    for ticker, summary in by_ticker.items():
        first_score = _safe_float(summary.get("first_score"))
        last_score = _safe_float(summary.get("last_score"))
        delta = last_score - first_score
        trend_rows.append(
            {
                "ticker": ticker,
                "count": int(summary.get("count", 0)),
                "first_at": summary.get("first_at"),
                "last_at": summary.get("last_at"),
                "first_score": round(first_score, 2),
                "last_score": round(last_score, 2),
                "score_delta": round(delta, 2),
                "best_score": round(_safe_float(summary.get("best_score")), 2),
                "best_confidence": round(_safe_float(summary.get("best_confidence")), 3),
                "tradeable_hits": int(summary.get("tradeable_hits", 0)),
                "reasons": sorted(summary.get("reasons") or []),
            }
        )

    strengthening = sorted(
        trend_rows,
        key=lambda row: (-_safe_float(row.get("score_delta")), -int(row.get("count", 0)), -_safe_float(row.get("best_score"))),
    )[: max(1, args.top)]
    fading = sorted(
        trend_rows,
        key=lambda row: (_safe_float(row.get("score_delta")), -int(row.get("count", 0)), -_safe_float(row.get("best_score"))),
    )[: max(1, args.top)]
    persistent = sorted(
        trend_rows,
        key=lambda row: (-int(row.get("count", 0)), -_safe_float(row.get("best_score"))),
    )[: max(1, args.top)]

    print("Strengthening")
    for row in strengthening:
        print(
            f"  {row.get('ticker','')} delta={_safe_float(row.get('score_delta')):+.1f} "
            f"last={_safe_float(row.get('last_score')):.1f} "
            f"best={_safe_float(row.get('best_score')):.1f} "
            f"alerts={int(row.get('count', 0))} "
            f"tradeable_hits={int(row.get('tradeable_hits', 0))}"
        )
    print()

    print("Fading")
    for row in fading:
        print(
            f"  {row.get('ticker','')} delta={_safe_float(row.get('score_delta')):+.1f} "
            f"last={_safe_float(row.get('last_score')):.1f} "
            f"best={_safe_float(row.get('best_score')):.1f} "
            f"alerts={int(row.get('count', 0))} "
            f"tradeable_hits={int(row.get('tradeable_hits', 0))}"
        )
    print()

    print("Most persistent")
    for row in persistent:
        print(
            f"  {row.get('ticker','')} alerts={int(row.get('count', 0))} "
            f"last={_safe_float(row.get('last_score')):.1f} "
            f"best={_safe_float(row.get('best_score')):.1f} "
            f"reasons={','.join((row.get('reasons') or [])[:3])}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
