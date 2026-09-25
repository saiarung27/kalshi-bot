#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from repo_bootstrap import bootstrap_repo_python

bootstrap_repo_python(Path(__file__).resolve().parents[1])

import httpx

from kalshi_bot.clients.rest import KalshiRestClient
from kalshi_bot.config import settings
from kalshi_bot.live_risk import LiveRiskManager
from kalshi_bot.orderbook import summarize_orderbook


def summarize_balance(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "balance": payload.get("balance"),
        "portfolio_value": payload.get("portfolio_value"),
        "available_balance": payload.get("available_balance"),
    }


def order_status_counts(payload: dict[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for order in payload.get("orders") or []:
        status = str(order.get("status") or "unknown")
        counts[status] = counts.get(status, 0) + 1
    return counts

def main() -> int:
    parser = argparse.ArgumentParser(description="Ticker-specific live order readiness check")
    parser.add_argument("--ticker", required=True)
    parser.add_argument("--max-cost", type=int, default=settings.live_order_max_cost_cents)
    parser.add_argument("--side", choices=["yes", "no"], default="yes")
    parser.add_argument("--price", "--yes-price", dest="price", type=int, default=1)
    args = parser.parse_args()

    client = KalshiRestClient()
    risk = LiveRiskManager()
    report: dict[str, Any] = {
        "env": settings.kalshi_env,
        "ticker": args.ticker,
        "side": args.side,
        "max_cost": args.max_cost,
        "price": args.price,
        "checks": {},
        "ready_for_live_small_order_preview": False,
        "ready_for_live_small_order": False,
    }
    try:
        if settings.kalshi_env != "prod":
            report["checks"]["env"] = {"ok": False, "error": "env_is_not_prod"}
        else:
            report["checks"]["env"] = {"ok": True}

        allowlist = settings.live_order_allowlist_ticker.strip()
        allowlist_ok = bool(allowlist) and allowlist == args.ticker
        report["checks"]["allowlist"] = {
            "ok": allowlist_ok,
            "configured_allowlist": allowlist,
        }

        submit_flag_ok = bool(settings.live_order_submit_enabled)
        report["checks"]["submit_enabled"] = {"ok": submit_flag_ok}

        if args.max_cost > settings.live_order_max_cost_cents:
            report["checks"]["max_cost"] = {
                "ok": False,
                "error": "max_cost_exceeds_cap",
                "configured_cap": settings.live_order_max_cost_cents,
            }
        else:
            report["checks"]["max_cost"] = {
                "ok": True,
                "configured_cap": settings.live_order_max_cost_cents,
            }

        if 1 <= args.price <= 99:
            report["checks"]["price"] = {"ok": True}
        else:
            report["checks"]["price"] = {"ok": False, "error": "price_out_of_range"}

        if not client.is_authenticated():
            report["checks"]["credentials"] = {"ok": False, "error": "credentials_not_configured"}
            print(json.dumps(report, indent=2))
            return 1
        report["checks"]["credentials"] = {"ok": True}

        try:
            balance = client.get_balance()
            report["checks"]["balance"] = {"ok": True, "summary": summarize_balance(balance)}
        except httpx.HTTPError as exc:
            report["checks"]["balance"] = {"ok": False, "error": str(exc)}

        try:
            positions = client.get_positions()
            market_positions = positions.get("market_positions") or []
            matching_positions = [row for row in market_positions if str(row.get("ticker") or "") == args.ticker]
            report["checks"]["positions"] = {
                "ok": True,
                "market_positions": len(market_positions),
                "matching_ticker_positions": len(matching_positions),
            }
        except httpx.HTTPError as exc:
            report["checks"]["positions"] = {"ok": False, "error": str(exc)}

        try:
            orders = client.get_orders(limit=100)
            open_like = [
                row for row in (orders.get("orders") or [])
                if str(row.get("status") or "").lower() in {"resting", "open", "pending"}
            ]
            matching_orders = [row for row in open_like if str(row.get("ticker") or "") == args.ticker]
            report["checks"]["orders"] = {
                "ok": True,
                "status_counts": order_status_counts(orders),
                "open_like_orders": len(open_like),
                "matching_ticker_open_like_orders": len(matching_orders),
            }
        except httpx.HTTPError as exc:
            report["checks"]["orders"] = {"ok": False, "error": str(exc)}

        try:
            market = client.get_market(args.ticker)
            yes_bid = float(market.get("yes_bid") or market.get("yes_bid_dollars") or 0)
            yes_ask = float(market.get("yes_ask") or market.get("yes_ask_dollars") or 0)
            report["checks"]["market"] = {
                "ok": True,
                "summary": {
                    "status": market.get("status"),
                    "yes_bid_dollars": yes_bid,
                    "yes_ask_dollars": yes_ask,
                    "last_price_dollars": float(market.get("last_price") or market.get("last_price_dollars") or 0),
                },
            }
        except httpx.HTTPError as exc:
            report["checks"]["market"] = {"ok": False, "error": str(exc)}

        try:
            orderbook = client.get_market_orderbook(args.ticker)
            top_levels = summarize_orderbook(orderbook)
            report["checks"]["orderbook"] = {
                "ok": True,
                "summary": top_levels,
            }
        except httpx.HTTPError as exc:
            report["checks"]["orderbook"] = {"ok": False, "error": str(exc)}

        orderbook_summary = report["checks"].get("orderbook", {}).get("summary", {})
        report["checks"]["orderbook_tradeability"] = {
            "ok": bool(orderbook_summary.get("tradeable")),
            "summary": orderbook_summary,
        }
        if args.side == "yes":
            side_entry_price = float(orderbook_summary.get("implied_yes_ask") or 0.0)
            side_exit_price = float(orderbook_summary.get("best_yes_bid") or 0.0)
            side_entry_size = float(orderbook_summary.get("implied_yes_ask_size") or 0.0)
            side_exit_size = float(orderbook_summary.get("best_yes_bid_size") or 0.0)
            side_entry_depth = float(orderbook_summary.get("no_depth_contracts") or 0.0)
            side_exit_depth = float(orderbook_summary.get("yes_depth_contracts") or 0.0)
        else:
            side_entry_price = float(orderbook_summary.get("implied_no_ask") or 0.0)
            side_exit_price = float(orderbook_summary.get("best_no_bid") or 0.0)
            side_entry_size = float(orderbook_summary.get("implied_no_ask_size") or 0.0)
            side_exit_size = float(orderbook_summary.get("best_no_bid_size") or 0.0)
            side_entry_depth = float(orderbook_summary.get("yes_depth_contracts") or 0.0)
            side_exit_depth = float(orderbook_summary.get("no_depth_contracts") or 0.0)
        bid_support_ratio = 0.0
        if side_entry_price > 0 and side_exit_price > 0:
            bid_support_ratio = min(1.0, side_exit_price / side_entry_price)
        side_tradeable = bool(
            side_entry_price > 0
            and side_exit_price > 0
            and side_entry_size >= settings.live_assist_min_top_book_contracts
            and side_exit_size >= settings.live_assist_min_top_book_contracts
            and side_entry_depth >= settings.live_assist_min_depth_contracts
            and side_exit_depth >= settings.live_assist_min_depth_contracts
            and bid_support_ratio >= settings.observe_execution_min_bid_ratio
        )
        report["checks"]["orderbook_side"] = {
            "ok": side_tradeable,
            "summary": {
                "side": args.side,
                "entry_price": side_entry_price,
                "exit_price": side_exit_price,
                "entry_size": side_entry_size,
                "exit_size": side_exit_size,
                "entry_depth_contracts": side_entry_depth,
                "exit_depth_contracts": side_exit_depth,
                "bid_support_ratio": round(bid_support_ratio, 4),
            },
        }

        if all(
            bool(report["checks"].get(key, {}).get("ok"))
            for key in ("balance", "positions", "orders")
        ):
            risk_report = risk.assess(
                ticker=args.ticker,
                planned_max_cost_cents=args.max_cost,
                balance_payload=balance,
                positions_payload=positions,
                orders_payload=orders,
                auto_halt_on_reconcile_mismatch=settings.live_auto_halt_on_reconcile_mismatch,
            )
            report["checks"]["risk"] = risk_report
        else:
            report["checks"]["risk"] = {
                "ok": False,
                "error": "risk_inputs_unavailable",
            }

        base_required_keys = [
            "env",
            "max_cost",
            "price",
            "credentials",
            "balance",
            "positions",
            "orders",
            "market",
            "orderbook",
            "risk",
            "orderbook_side",
        ]
        preview_ok = all(bool(report["checks"].get(key, {}).get("ok")) for key in base_required_keys)
        submit_ok = preview_ok and allowlist_ok and submit_flag_ok
        report["ready_for_live_small_order_preview"] = preview_ok
        report["ready_for_live_small_order"] = submit_ok
        print(json.dumps(report, indent=2))
        return 0 if preview_ok else 1
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
