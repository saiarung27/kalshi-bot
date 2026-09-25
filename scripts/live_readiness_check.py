#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from repo_bootstrap import bootstrap_repo_python

bootstrap_repo_python(Path(__file__).resolve().parents[1])

import httpx

from kalshi_bot.clients.rest import KalshiRestClient
from kalshi_bot.clients.websocket import KalshiWebSocketClient
from kalshi_bot.config import settings
from kalshi_bot.live_risk import LiveRiskManager


async def check_websocket() -> dict[str, Any]:
    client = KalshiWebSocketClient()
    try:
        async for message in client.stream(channels=["ticker"], market_tickers=[]):
            message_type = str(message.get("type") or "")
            if message_type in {"subscribed", "ok"}:
                return {"ok": True, "message_type": message_type, "message": message}
            if message_type == "error":
                return {"ok": False, "message_type": message_type, "message": message}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": False, "error": "no websocket response"}


def summarize_balance(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "balance": payload.get("balance"),
        "portfolio_value": payload.get("portfolio_value"),
        "available_balance": payload.get("available_balance"),
    }


def summarize_limits(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "read_limit": payload.get("read_limit"),
        "write_limit": payload.get("write_limit"),
        "tier": payload.get("tier"),
        "scopes": payload.get("scopes"),
    }


def main() -> int:
    client = KalshiRestClient()
    risk = LiveRiskManager()
    report: dict[str, Any] = {
        "env": settings.kalshi_env,
        "rest_base_url": settings.rest_base_url,
        "ws_url": settings.ws_url,
        "checks": {},
        "ready_for_live_trading": False,
    }

    try:
        if not client.is_authenticated():
            report["checks"]["credentials"] = {"ok": False, "error": "credentials_not_configured"}
            print(json.dumps(report, indent=2))
            return 1

        report["checks"]["credentials"] = {"ok": True}

        try:
            limits = client.get_account_limits()
            report["checks"]["account_limits"] = {"ok": True, "summary": summarize_limits(limits)}
        except httpx.HTTPError as exc:
            report["checks"]["account_limits"] = {"ok": False, "error": str(exc)}

        try:
            balance = client.get_balance()
            report["checks"]["balance"] = {"ok": True, "summary": summarize_balance(balance)}
        except httpx.HTTPError as exc:
            report["checks"]["balance"] = {"ok": False, "error": str(exc)}

        try:
            positions = client.get_positions()
            report["checks"]["positions"] = {
                "ok": True,
                "market_positions": len(positions.get("market_positions") or []),
                "event_positions": len(positions.get("event_positions") or []),
            }
        except httpx.HTTPError as exc:
            report["checks"]["positions"] = {"ok": False, "error": str(exc)}

        try:
            orders = client.get_orders(limit=100)
            open_like_orders = [
                row for row in (orders.get("orders") or [])
                if str(row.get("status") or "").lower() in {"resting", "open", "pending"}
            ]
            report["checks"]["orders"] = {
                "ok": True,
                "open_like_orders": len(open_like_orders),
            }
        except httpx.HTTPError as exc:
            report["checks"]["orders"] = {"ok": False, "error": str(exc)}

        if all(bool(report["checks"].get(key, {}).get("ok")) for key in ("balance", "positions", "orders")):
            report["checks"]["risk"] = risk.assess(
                balance_payload=balance,
                positions_payload=positions,
                orders_payload=orders,
                auto_halt_on_reconcile_mismatch=settings.live_auto_halt_on_reconcile_mismatch,
            )
        else:
            report["checks"]["risk"] = {"ok": False, "error": "risk_inputs_unavailable"}

        report["checks"]["websocket"] = asyncio.run(check_websocket())

        all_ok = all(
            bool(item.get("ok"))
            for item in report["checks"].values()
        )
        report["ready_for_live_trading"] = bool(all_ok and settings.kalshi_env == "prod")
        if settings.kalshi_env != "prod":
            report["warning"] = "env_is_not_prod"

        print(json.dumps(report, indent=2))
        return 0 if report["ready_for_live_trading"] else 1
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
