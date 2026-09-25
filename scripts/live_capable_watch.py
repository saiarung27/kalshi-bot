#!/usr/bin/env python3
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from typing import Any

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from repo_bootstrap import bootstrap_repo_python

bootstrap_repo_python(Path(__file__).resolve().parents[1])

import httpx

from kalshi_bot.clients.rest import KalshiRestClient
from kalshi_bot.config import settings
from kalshi_bot.live_assist import load_assisted_queue, promotion_status
from kalshi_bot.live_risk import LiveRiskManager
from kalshi_bot.orderbook import summarize_orderbook
from kalshi_bot.utils.persistence import append_jsonl


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Alert on names that are close to live-capable promotion.")
    parser.add_argument("--top", type=int, default=10, help="Rows to inspect after ranking")
    parser.add_argument(
        "--minutes",
        type=int,
        default=settings.live_assist_queue_window_minutes,
        help="Recent observe window to inspect",
    )
    parser.add_argument(
        "--max-blockers",
        type=int,
        default=1,
        help="Maximum number of remaining blockers to alert on",
    )
    return parser


def risk_gate_status(risk_report: dict[str, Any]) -> tuple[bool, list[str]]:
    checks = risk_report.get("checks") or {}
    blockers: list[str] = []
    for name in (
        "kill_switch",
        "min_balance",
        "daily_loss_cap",
        "total_exposure",
        "ticker_exposure",
        "open_positions",
        "planned_order_notional",
        "order_rate",
        "open_orders",
        "reconcile",
    ):
        if checks.get(name, {}).get("ok"):
            continue
        blockers.append(name)
    return bool(risk_report.get("ok")) and not blockers, blockers


def main() -> int:
    args = build_parser().parse_args()
    rows = load_assisted_queue(max(1, args.top * 5), minutes=args.minutes)
    if not rows:
        print("No assisted queue candidates found in the selected window.")
        return 1

    client = KalshiRestClient()
    risk = LiveRiskManager()
    watch_rows: list[dict[str, Any]] = []
    try:
        balance = client.get_balance() if client.is_authenticated() else {}
        positions = client.get_positions() if client.is_authenticated() else {}
        orders = client.get_orders(limit=100) if client.is_authenticated() else {}
        for row in rows:
            candidate = row.get("candidate") or {}
            ticker = str(row.get("ticker") or "")
            side = str(candidate.get("trade_side") or "yes").lower()
            if not ticker:
                continue
            fetch_error = ""
            tradeability = {"tradeable": False}
            try:
                orderbook = client.get_market_orderbook(ticker)
                tradeability = side_tradeability_summary(summarize_orderbook(orderbook), side=side)
            except (httpx.HTTPError, RuntimeError) as exc:
                fetch_error = str(exc)

            risk_report = risk.assess(
                ticker=ticker,
                planned_max_cost_cents=settings.live_order_max_cost_cents,
                balance_payload=balance,
                positions_payload=positions,
                orders_payload=orders,
                auto_halt_on_reconcile_mismatch=False,
            )
            risk_ok, risk_blockers = risk_gate_status(risk_report)
            promotion = promotion_status(candidate, tradeable_now=bool(tradeability.get("tradeable")))
            history = promotion.get("history") or {}
            blockers = list(promotion.get("blockers") or [])
            blockers.extend(f"risk:{name}" for name in risk_blockers)
            blockers = list(dict.fromkeys(blockers))

            if len(blockers) > max(1, args.max_blockers):
                continue

            payload = {
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                "ticker": ticker,
                "side": side,
                "edge_bps": _safe_float(candidate.get("edge_bps")),
                "confidence": _safe_float(candidate.get("confidence")),
                "execution_quality_score": _safe_float(candidate.get("execution_quality_score")),
                "tradeable_now": bool(tradeability.get("tradeable")),
                "history_eligible": bool(history.get("eligible")),
                "live_capable_now": bool(promotion.get("live_capable_now") and risk_ok),
                "risk_eligible": risk_ok,
                "blockers": blockers,
                "history": history,
                "tradeability": tradeability,
                "fetch_error": fetch_error,
            }
            watch_rows.append(payload)
            append_jsonl(str(settings.live_capable_watch_log_file), payload)
    finally:
        client.close()

    if not watch_rows:
        print("No near-promotion alerts in the selected window.")
        return 0

    watch_rows.sort(
        key=lambda row: (
            len(row["blockers"]),
            not row["tradeable_now"],
            -row["confidence"],
            -row["edge_bps"],
        )
    )

    print("Live-capable promotion watch")
    print(f"Window: last {args.minutes}m")
    print(f"Alert rule: blockers<={args.max_blockers}")
    print(f"Log: {settings.live_capable_watch_log_file}")
    print()
    for index, row in enumerate(watch_rows[: max(1, args.top)], start=1):
        print(
            f"{index}. {row['ticker']} side={row['side'].upper()} "
            f"edge={row['edge_bps']:+.0f}bps conf={row['confidence']:.2f} "
            f"xq={row['execution_quality_score']:.2f} "
            f"tradeable={'yes' if row['tradeable_now'] else 'no'} "
            f"history={'yes' if row['history_eligible'] else 'no'} "
            f"risk={'yes' if row['risk_eligible'] else 'no'} "
            f"blockers={','.join(row['blockers'])}"
        )
        print(
            f"   hist_samples={row['history'].get('sample_count')} "
            f"hist_score={float(row['history'].get('effective_score', 0.0) or 0.0):.2f} "
            f"family_score={float(row['history'].get('family_score', 0.0) or 0.0):.2f}"
        )
        print(
            f"   book entry={float(row['tradeability'].get('entry_price', 0.0) or 0.0):.3f} "
            f"exit={float(row['tradeability'].get('exit_price', 0.0) or 0.0):.3f} "
            f"entry_sz={float(row['tradeability'].get('entry_size', 0.0) or 0.0):.0f} "
            f"exit_sz={float(row['tradeability'].get('exit_size', 0.0) or 0.0):.0f} "
            f"bid_support={float(row['tradeability'].get('bid_support_ratio', 0.0) or 0.0):.2f}"
        )
        if row["fetch_error"]:
            print(f"   orderbook_error={row['fetch_error']}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
