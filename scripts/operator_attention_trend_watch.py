#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from kalshi_bot.config import settings
from kalshi_bot.utils.persistence import append_jsonl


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
    parser = argparse.ArgumentParser(description="Watch attention alerts for strengthening or fading trend shifts.")
    parser.add_argument("--limit", type=int, default=1000, help="Max attention alerts to load from disk")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--interval", type=float, default=20.0, help="Refresh interval in seconds")
    parser.add_argument("--max-cycles", type=int, default=0, help="Optional max refresh cycles; 0 means forever")
    parser.add_argument(
        "--min-delta",
        type=float,
        default=settings.operator_attention_trend_min_delta,
        help="Minimum attention-score change required to emit a trend alert",
    )
    parser.add_argument("--no-log", action="store_true", help="Do not append trend alerts to the trend log")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    seen: set[str] = set()
    cycle = 0

    while True:
        cycle += 1
        alerts = _recent_alerts(_load_alerts(max(1, args.limit)), minutes=max(1, args.minutes))
        by_ticker: dict[str, list[dict[str, Any]]] = {}
        for row in alerts:
            ticker = str(row.get("ticker") or "")
            if not ticker:
                continue
            by_ticker.setdefault(ticker, []).append(row)

        now = datetime.now(timezone.utc).isoformat()
        print(f"\n{'=' * 18} TREND CYCLE {cycle} {'=' * 18}")
        print(f"Refreshed at {now}")

        emitted = 0
        for ticker, rows in sorted(by_ticker.items()):
            ordered = sorted(rows, key=lambda row: str(row.get("recorded_at") or ""))
            if len(ordered) < 2:
                continue
            first = ordered[0]
            last = ordered[-1]
            delta = _safe_float(last.get("attention_score")) - _safe_float(first.get("attention_score"))
            if abs(delta) < float(args.min_delta):
                continue
            direction = "strengthening" if delta > 0 else "fading"
            key = f"{ticker}|{direction}|{delta:.2f}|{last.get('recorded_at','')}"
            if key in seen:
                continue
            seen.add(key)
            emitted += 1
            print(
                f"[trend] ticker={ticker} side={str(last.get('side') or 'yes').upper()} "
                f"direction={direction} delta={delta:+.1f} "
                f"first={_safe_float(first.get('attention_score')):.1f} "
                f"last={_safe_float(last.get('attention_score')):.1f} "
                f"alerts={len(ordered)} reasons={','.join(last.get('reasons') or [])}"
            )
            if not args.no_log:
                append_jsonl(
                    str(settings.operator_attention_trend_log_file),
                    {
                        "recorded_at": now,
                        "ticker": ticker,
                        "side": last.get("side"),
                        "direction": direction,
                        "attention_score_delta": round(delta, 2),
                        "first_score": round(_safe_float(first.get("attention_score")), 2),
                        "last_score": round(_safe_float(last.get("attention_score")), 2),
                        "alert_count": len(ordered),
                        "reasons": last.get("reasons"),
                    },
                )

        if emitted == 0:
            print("No new trend alerts this cycle.")

        if args.max_cycles > 0 and cycle >= args.max_cycles:
            break
        time.sleep(max(1.0, float(args.interval)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
