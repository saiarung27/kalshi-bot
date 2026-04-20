#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from kalshi_bot.clients.rest import KalshiRestClient
from kalshi_bot.config import settings
from kalshi_bot.live_assist import load_assisted_queue, promotion_status
from kalshi_bot.orderbook import summarize_orderbook


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def parse_recorded_at(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def load_recent_jsonl(path: Path, limit: int) -> list[dict]:
    if not path.exists():
        return []
    rows: list[dict] = []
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


def filter_recent_rows(rows: list[dict], minutes: int) -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    filtered: list[dict] = []
    for row in rows:
        recorded_at = parse_recorded_at(str(row.get("recorded_at") or ""))
        if recorded_at is None:
            continue
        if recorded_at >= cutoff:
            filtered.append(row)
    return filtered


def side_tradeability_summary(book: dict[str, Any], *, side: str) -> dict[str, Any]:
    if side == "yes":
        entry_price = float(book.get("implied_yes_ask") or 0.0)
        exit_price = float(book.get("best_yes_bid") or 0.0)
        entry_size = float(book.get("implied_yes_ask_size") or 0.0)
        exit_size = float(book.get("best_yes_bid_size") or 0.0)
        entry_depth = float(book.get("no_depth_contracts") or 0.0)
        exit_depth = float(book.get("yes_depth_contracts") or 0.0)
    else:
        entry_price = float(book.get("implied_no_ask") or 0.0)
        exit_price = float(book.get("best_no_bid") or 0.0)
        entry_size = float(book.get("implied_no_ask_size") or 0.0)
        exit_size = float(book.get("best_no_bid_size") or 0.0)
        entry_depth = float(book.get("yes_depth_contracts") or 0.0)
        exit_depth = float(book.get("no_depth_contracts") or 0.0)

    bid_support_ratio = 0.0
    if entry_price > 0 and exit_price > 0:
        bid_support_ratio = min(1.0, exit_price / entry_price)

    tradeable = bool(
        entry_price > 0
        and exit_price > 0
        and entry_size >= settings.live_assist_min_top_book_contracts
        and exit_size >= settings.live_assist_min_top_book_contracts
        and entry_depth >= settings.live_assist_min_depth_contracts
        and exit_depth >= settings.live_assist_min_depth_contracts
        and bid_support_ratio >= settings.observe_execution_min_bid_ratio
    )
    return {
        "tradeable": tradeable,
        "entry_price": round(entry_price, 4),
        "exit_price": round(exit_price, 4),
        "entry_size": round(entry_size, 2),
        "exit_size": round(exit_size, 2),
        "entry_depth": round(entry_depth, 2),
        "exit_depth": round(exit_depth, 2),
        "bid_support_ratio": round(bid_support_ratio, 4),
    }


def recent_promotion_watch(minutes: int, limit: int) -> list[dict]:
    rows = load_recent_jsonl(settings.live_capable_watch_log_file, limit=max(limit * 5, 50))
    rows = filter_recent_rows(rows, minutes)
    deduped: dict[str, dict] = {}
    for row in rows:
        ticker = str(row.get("ticker") or "")
        if not ticker:
            continue
        deduped[ticker] = row
    recent = list(deduped.values())
    recent.sort(
        key=lambda row: (
            len(row.get("blockers") or []),
            not bool(row.get("tradeable_now")),
            -_safe_float(row.get("confidence")),
            -_safe_float(row.get("edge_bps")),
        )
    )
    return recent[:limit]


def closest_to_live_capable(rows: list[dict], *, top: int) -> list[dict]:
    client = KalshiRestClient()
    try:
        items: list[dict] = []
        for row in rows:
            candidate = row.get("candidate") or {}
            ticker = str(row.get("ticker") or "")
            side = str(candidate.get("trade_side") or "yes").lower()
            if not ticker:
                continue
            tradeable_now = False
            try:
                orderbook = client.get_market_orderbook(ticker)
                tradeability = side_tradeability_summary(summarize_orderbook(orderbook), side=side)
                tradeable_now = bool(tradeability.get("tradeable"))
            except (httpx.HTTPError, RuntimeError):
                tradeability = {"tradeable": False}
            promotion = promotion_status(candidate, tradeable_now=tradeable_now)
            items.append(
                {
                    "ticker": ticker,
                    "candidate": candidate,
                    "promotion": promotion,
                    "tradeable_now": tradeable_now,
                }
            )
    finally:
        client.close()

    items.sort(
        key=lambda row: (
            not bool((row.get("promotion") or {}).get("live_capable_now")),
            float((row.get("promotion") or {}).get("distance", 999.0) or 999.0),
            -_safe_float((row.get("candidate") or {}).get("edge_bps")),
        )
    )
    return items[:top]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Single-screen operator dashboard for live readiness.")
    parser.add_argument("--top", type=int, default=5, help="Rows to show per section")
    parser.add_argument(
        "--minutes",
        type=int,
        default=settings.live_assist_queue_window_minutes,
        help="Recent window to inspect",
    )
    return parser


def gather_dashboard(*, top: int, minutes: int) -> dict[str, Any]:
    queue_rows = load_assisted_queue(max(1, top * 5), minutes=minutes)
    watch_rows = recent_promotion_watch(minutes, top)
    promotion_rows = closest_to_live_capable(queue_rows, top=top)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "minutes": minutes,
        "top": top,
        "queue_rows": queue_rows[:top],
        "watch_rows": watch_rows,
        "promotion_rows": promotion_rows,
    }


def render_dashboard(snapshot: dict[str, Any]) -> None:
    minutes = int(snapshot.get("minutes", settings.live_assist_queue_window_minutes) or settings.live_assist_queue_window_minutes)
    top = int(snapshot.get("top", 5) or 5)
    queue_rows = list(snapshot.get("queue_rows") or [])
    watch_rows = list(snapshot.get("watch_rows") or [])
    promotion_rows = list(snapshot.get("promotion_rows") or [])

    print("Operator dashboard")
    print(f"Window: last {minutes}m")
    print()

    print("Top assisted queue")
    if not queue_rows:
        print("  none")
    else:
        for row in queue_rows[:top]:
            candidate = row.get("candidate") or {}
            print(
                f"  {row.get('ticker','')} side={str(candidate.get('trade_side','yes')).upper()} "
                f"edge={_safe_float(candidate.get('edge_bps')):+.0f}bps "
                f"conf={_safe_float(candidate.get('confidence')):.2f} "
                f"xq={_safe_float(candidate.get('execution_quality_score')):.2f} "
                f"score={_safe_float(row.get('queue_score')):+.1f}"
            )
    print()

    print("Near-promotion alerts")
    if not watch_rows:
        print("  none")
    else:
        for row in watch_rows:
            print(
                f"  {row.get('ticker','')} side={str(row.get('side','yes')).upper()} "
                f"blockers={','.join(row.get('blockers') or [])} "
                f"tradeable={'yes' if row.get('tradeable_now') else 'no'} "
                f"hist={'yes' if row.get('history_eligible') else 'no'} "
                f"conf={_safe_float(row.get('confidence')):.2f}"
            )
    print()

    print("Closest to live-capable")
    if not promotion_rows:
        print("  none")
    else:
        for row in promotion_rows:
            candidate = row.get("candidate") or {}
            promotion = row.get("promotion") or {}
            history = promotion.get("history") or {}
            print(
                f"  {row.get('ticker','')} side={str(candidate.get('trade_side','yes')).upper()} "
                f"distance={_safe_float(promotion.get('distance')):.2f} "
                f"blockers={','.join(promotion.get('blockers') or [])} "
                f"tradeable={'yes' if row.get('tradeable_now') else 'no'} "
                f"hist_samples={int(history.get('sample_count', 0) or 0)} "
                f"hist_score={_safe_float(history.get('effective_score')):.2f} "
                f"family_score={_safe_float(history.get('family_score')):.2f}"
            )


def main() -> int:
    args = build_parser().parse_args()
    render_dashboard(gather_dashboard(top=args.top, minutes=args.minutes))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
