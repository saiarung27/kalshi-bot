#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from repo_bootstrap import bootstrap_repo_python

bootstrap_repo_python(Path(__file__).resolve().parents[1])

from kalshi_bot.config import settings
from kalshi_bot.clients.rest import KalshiRestClient
from kalshi_bot.demo_executor import DemoOrderExecutor
from kalshi_bot.models import OrderPreviewRequest
from kalshi_bot.observe_memory import ObserveLiquidityMemory
from kalshi_bot.signal_journal import build_signal_id, find_recent_signal_for_ticker, record_signal_event


ROOT = Path(__file__).resolve().parents[1]


def run_preflight() -> dict:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "live_readiness_check.py")],
        capture_output=True,
        text=True,
    )
    output = (proc.stdout or proc.stderr or "").strip()
    try:
        return json.loads(output)
    except Exception:
        return {"ready_for_live_trading": False, "parse_error": output}


def run_order_readiness(ticker: str, *, side: str, price: int, max_cost: int) -> dict:
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "live_order_readiness_check.py"),
            "--ticker",
            ticker,
            "--side",
            side,
            "--price",
            str(price),
            "--max-cost",
            str(max_cost),
        ],
        capture_output=True,
        text=True,
    )
    output = (proc.stdout or proc.stderr or "").strip()
    try:
        return json.loads(output)
    except Exception:
        return {"ready_for_live_small_order": False, "parse_error": output}


def _safe_float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def run_sell_position_check(ticker: str, *, side: str, count: int) -> dict:
    client = KalshiRestClient()
    try:
        positions = client.get_positions()
    finally:
        client.close()

    market_positions = positions.get("market_positions") or []
    matching = [row for row in market_positions if str(row.get("ticker") or "") == ticker]
    signed_position = sum(_safe_float(row.get("position_fp") or row.get("position")) for row in matching)
    available_contracts = signed_position if side == "yes" else abs(min(signed_position, 0.0))
    return {
        "ok": available_contracts >= count,
        "ticker": ticker,
        "side": side,
        "count": count,
        "signed_position_fp": signed_position,
        "available_contracts": available_contracts,
        "matching_ticker_positions": len(matching),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Hard-capped manual live Kalshi order test")
    parser.add_argument("--ticker", required=True)
    parser.add_argument("--action", choices=["buy", "sell"], default="buy")
    parser.add_argument("--side", choices=["yes", "no"], default="yes")
    parser.add_argument("--price", "--yes-price", dest="price", type=int, required=True)
    parser.add_argument("--max-cost", type=int, default=settings.live_order_max_cost_cents)
    parser.add_argument(
        "--time-in-force",
        choices=[
            "ioc",
            "fok",
            "gtc",
            "immediate_or_cancel",
            "fill_or_kill",
            "good_till_canceled",
        ],
        default="immediate_or_cancel",
    )
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--idempotency-key", default="")
    parser.add_argument("--submit", action="store_true")
    return parser


def ensure_live_guardrails(args) -> None:
    if settings.kalshi_env != "prod":
        raise SystemExit("Live small order requires KALSHI_ENV=prod")
    if args.count != 1:
        raise SystemExit("Live small order only supports --count 1")
    if args.max_cost > settings.live_order_max_cost_cents:
        raise SystemExit(
            f"--max-cost exceeds LIVE_ORDER_MAX_COST_CENTS ({settings.live_order_max_cost_cents})"
        )
    allowlist = settings.live_order_allowlist_ticker.strip()
    if allowlist and args.ticker.strip() != allowlist:
        raise SystemExit(
            f"--ticker must match LIVE_ORDER_ALLOWLIST_TICKER ({allowlist})"
        )
    if args.action == "sell" and args.time_in_force not in {"ioc", "immediate_or_cancel"}:
        raise SystemExit("Manual live exits only support immediate_or_cancel")


def main() -> int:
    args = build_parser().parse_args()
    ensure_live_guardrails(args)
    observe_memory = ObserveLiquidityMemory()
    event_key = observe_memory.event_key_for_ticker(args.ticker)
    recent_signal = find_recent_signal_for_ticker(args.ticker)
    fallback_signal_id = str(
        (recent_signal or {}).get("signal_id")
        or build_signal_id(args.ticker, args.side, args.price, args.max_cost, args.submit)
    )

    preflight = run_preflight()
    print("[live-small-order] preflight")
    print(json.dumps(preflight, indent=2))
    if not preflight.get("ready_for_live_trading"):
        record_signal_event(
            stage="live_order_blocked_preflight",
            ticker=args.ticker,
            signal_id=fallback_signal_id,
            candidate=(recent_signal or {}).get("candidate") or {},
            signal_context=(recent_signal or {}).get("signal_context") or {},
            readiness_summary={"preflight": preflight},
            order_request={
                "ticker": args.ticker,
                "action": args.action,
                "side": args.side,
                "price": args.price,
                "max_cost": args.max_cost,
                "submit": bool(args.submit),
            },
            notes="preflight_failed",
        )
        observe_memory.record_outcome(
            market_ticker=args.ticker,
            event_key=event_key,
            stage="live_order_blocked_preflight",
            side=args.side,
        )
        raise SystemExit("Preflight failed; refusing live order test")

    sell_position_check = {}
    if args.action == "sell":
        sell_position_check = run_sell_position_check(args.ticker, side=args.side, count=args.count)
        print("\n[live-small-order] sell-position-check")
        print(json.dumps(sell_position_check, indent=2))
        if not sell_position_check.get("ok"):
            record_signal_event(
                stage="live_order_blocked_sell_position",
                ticker=args.ticker,
                signal_id=fallback_signal_id,
                candidate=(recent_signal or {}).get("candidate") or {},
                signal_context=(recent_signal or {}).get("signal_context") or {},
                readiness_summary={"sell_position_check": sell_position_check},
                order_request={
                    "ticker": args.ticker,
                    "action": args.action,
                    "side": args.side,
                    "price": args.price,
                    "max_cost": args.max_cost,
                    "submit": bool(args.submit),
                },
                notes="insufficient_position_to_sell",
            )
            observe_memory.record_outcome(
                market_ticker=args.ticker,
                event_key=event_key,
                stage="live_order_blocked_sell_position",
                side=args.side,
            )
            raise SystemExit("No sufficient matching live position to sell")

    readiness_max_cost = 0 if args.action == "sell" else args.max_cost
    readiness = run_order_readiness(args.ticker, side=args.side, price=args.price, max_cost=readiness_max_cost)
    print("\n[live-small-order] ticker-readiness")
    print(json.dumps(readiness, indent=2))
    if not readiness.get("ready_for_live_small_order_preview"):
        record_signal_event(
            stage="live_order_blocked_readiness",
            ticker=args.ticker,
            signal_id=fallback_signal_id,
            candidate=(recent_signal or {}).get("candidate") or {},
            signal_context=(recent_signal or {}).get("signal_context") or {},
            risk_summary=readiness.get("checks", {}).get("risk", {}),
            readiness_summary=readiness,
            order_request={
                "ticker": args.ticker,
                "action": args.action,
                "side": args.side,
                "price": args.price,
                "max_cost": args.max_cost,
                "submit": bool(args.submit),
            },
            notes="ticker_readiness_failed",
        )
        observe_memory.record_outcome(
            market_ticker=args.ticker,
            event_key=event_key,
            stage="live_order_blocked_readiness",
            side=args.side,
        )
        raise SystemExit("Ticker-specific readiness failed; refusing live order preview")

    request = OrderPreviewRequest(
        ticker=args.ticker,
        side=args.side,
        action=args.action,
        count=args.count,
        yes_price=args.price,
        max_cost=args.max_cost,
        time_in_force=args.time_in_force,
        idempotency_key=args.idempotency_key,
        signal_id=fallback_signal_id,
    )

    executor = DemoOrderExecutor()
    try:
        preview = executor.preview(request)
        signal_id = str((recent_signal or {}).get("signal_id") or request.client_order_id() or fallback_signal_id)
        record_signal_event(
            stage="live_order_preview",
            ticker=args.ticker,
            signal_id=signal_id,
            candidate=(recent_signal or {}).get("candidate") or {},
            signal_context=(recent_signal or {}).get("signal_context") or {},
            market_summary={
                "ticker": preview["market"].get("ticker"),
                "title": preview["market"].get("title"),
                "status": preview["market"].get("status"),
                "yes_bid_dollars": preview["market"].get("yes_bid_dollars"),
                "yes_ask_dollars": preview["market"].get("yes_ask_dollars"),
                "last_price_dollars": preview["market"].get("last_price_dollars"),
            },
            orderbook_summary=preview["orderbook"],
            risk_summary=readiness.get("checks", {}).get("risk", {}),
            readiness_summary={**readiness, "sell_position_check": sell_position_check},
            order_request=request.model_dump(),
            order_payload=preview["payload"],
            notes="live_preview_generated",
        )
        observe_memory.record_outcome(
            market_ticker=args.ticker,
            event_key=event_key,
            stage="live_order_preview",
            side=args.side,
        )
        print("\nMarket snapshot:")
        print(
            json.dumps(
                {
                    "ticker": preview["market"].get("ticker"),
                    "title": preview["market"].get("title"),
                    "status": preview["market"].get("status"),
                    "yes_bid_dollars": preview["market"].get("yes_bid_dollars"),
                    "yes_ask_dollars": preview["market"].get("yes_ask_dollars"),
                    "last_price_dollars": preview["market"].get("last_price_dollars"),
                    "requested_side": args.side,
                    "requested_action": args.action,
                },
                indent=2,
            )
        )
        print("\nHard-capped order payload:")
        print(json.dumps(preview["payload"], indent=2))
        print("\nOrderbook snapshot:")
        print(json.dumps(preview["orderbook"], indent=2))

        if not args.submit:
            print("\nPreview only. Add --submit to place this live order.")
            return 0

        if not readiness.get("ready_for_live_small_order"):
            record_signal_event(
                stage="live_order_blocked_submit_readiness",
                ticker=args.ticker,
                signal_id=signal_id,
                candidate=(recent_signal or {}).get("candidate") or {},
                signal_context=(recent_signal or {}).get("signal_context") or {},
                readiness_summary={**readiness, "sell_position_check": sell_position_check},
                order_request=request.model_dump(),
                order_payload=preview["payload"],
                notes="submit_readiness_failed",
            )
            observe_memory.record_outcome(
                market_ticker=args.ticker,
                event_key=event_key,
                stage="live_order_blocked_submit_readiness",
                side=args.side,
            )
            raise SystemExit("Ticker-specific submit readiness failed; refusing live order submission")
        if not settings.live_order_submit_enabled:
            record_signal_event(
                stage="live_order_blocked_submit_flag",
                ticker=args.ticker,
                signal_id=signal_id,
                candidate=(recent_signal or {}).get("candidate") or {},
                signal_context=(recent_signal or {}).get("signal_context") or {},
                readiness_summary=readiness,
                order_request=request.model_dump(),
                order_payload=preview["payload"],
                notes="submit_flag_disabled",
            )
            observe_memory.record_outcome(
                market_ticker=args.ticker,
                event_key=event_key,
                stage="live_order_blocked_submit_flag",
                side=args.side,
            )
            raise SystemExit("LIVE_ORDER_SUBMIT_ENABLED must be true before live submission")

        response = executor.submit(request)
        print("\nCreate-order response:")
        print(json.dumps(response, indent=2))

        sync = executor.sync()
        record_signal_event(
            stage="live_order_submitted",
            ticker=args.ticker,
            signal_id=signal_id,
            candidate=(recent_signal or {}).get("candidate") or {},
            signal_context=(recent_signal or {}).get("signal_context") or {},
            market_summary={
                "ticker": preview["market"].get("ticker"),
                "title": preview["market"].get("title"),
                "status": preview["market"].get("status"),
                "yes_bid_dollars": preview["market"].get("yes_bid_dollars"),
                "yes_ask_dollars": preview["market"].get("yes_ask_dollars"),
                "last_price_dollars": preview["market"].get("last_price_dollars"),
            },
            orderbook_summary=preview["orderbook"],
            risk_summary=readiness.get("checks", {}).get("risk", {}),
            readiness_summary=readiness,
            order_request=request.model_dump(),
            order_payload=preview["payload"],
            submit_response=response,
            sync_summary=sync,
            notes="live_order_submitted_and_synced",
        )
        observe_memory.record_outcome(
            market_ticker=args.ticker,
            event_key=event_key,
            stage="live_order_submitted",
            side=args.side,
        )
        print("\nPost-submit sync:")
        print(json.dumps(sync, indent=2))
        return 0
    finally:
        executor.close()


if __name__ == "__main__":
    raise SystemExit(main())
