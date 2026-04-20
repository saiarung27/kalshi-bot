#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json

import httpx

from kalshi_bot.clients.rest import KalshiRestClient
from kalshi_bot.live_risk import LiveRiskManager


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Inspect or toggle the live kill switch.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--enable", action="store_true", help="Enable the live kill switch")
    group.add_argument("--disable", action="store_true", help="Disable the live kill switch")
    parser.add_argument("--reason", default="", help="Optional operator reason to store with the change")
    parser.add_argument(
        "--with-account",
        action="store_true",
        help="Also fetch balance, positions, and orders and print a live risk assessment",
    )
    parser.add_argument("--ticker", default="", help="Optional ticker context for per-market exposure")
    parser.add_argument("--max-cost", type=int, default=0, help="Optional planned max cost in cents")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    risk = LiveRiskManager()

    if args.enable:
        state = risk.enable_kill_switch(reason=args.reason)
        print(json.dumps({"action": "enabled", "state": state.model_dump()}, indent=2))
        return 0
    if args.disable:
        state = risk.disable_kill_switch(reason=args.reason)
        print(json.dumps({"action": "disabled", "state": state.model_dump()}, indent=2))
        return 0

    report: dict = {"state": risk.snapshot()}
    if args.with_account:
        client = KalshiRestClient()
        try:
            balance = client.get_balance()
            positions = client.get_positions()
            orders = client.get_orders(limit=100)
            report["risk"] = risk.assess(
                ticker=args.ticker,
                planned_max_cost_cents=args.max_cost,
                balance_payload=balance,
                positions_payload=positions,
                orders_payload=orders,
            )
        except (httpx.HTTPError, RuntimeError) as exc:
            report["risk"] = {"ok": False, "error": str(exc)}
        finally:
            client.close()

    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
