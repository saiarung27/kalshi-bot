#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from repo_bootstrap import bootstrap_repo_python

bootstrap_repo_python(Path(__file__).resolve().parents[1])

import httpx

from kalshi_bot.clients.rest import KalshiRestClient
from kalshi_bot.config import settings
from kalshi_bot.live_assist import promotion_status
from kalshi_bot.live_risk import LiveRiskManager
from kalshi_bot.orderbook import summarize_orderbook
from live_capable_report import side_tradeability_summary
from live_readiness_check import check_websocket


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _status(ok: bool) -> str:
    return "PASS" if ok else "FAIL"


def _find_candidate_row(ticker: str, side: str) -> dict[str, Any] | None:
    from kalshi_bot.live_assist import load_assisted_queue

    rows = load_assisted_queue(top=250, minutes=settings.live_assist_queue_window_minutes)
    for row in rows:
        candidate = row.get("candidate") or {}
        if str(row.get("ticker") or "") != ticker:
            continue
        if str(candidate.get("trade_side") or "yes").lower() != side:
            continue
        return row
    return None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Evaluate the first-live-order checklist for a single ticker.")
    parser.add_argument("--ticker", required=True, help="Exact Kalshi ticker to evaluate")
    parser.add_argument("--side", choices=["yes", "no"], default="yes", help="Side to evaluate")
    parser.add_argument("--price", type=int, default=1, help="Planned live order price in cents")
    parser.add_argument("--max-cost", type=int, default=settings.live_order_max_cost_cents, help="Planned max cost in cents")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    side = args.side.lower()
    client = KalshiRestClient()
    risk = LiveRiskManager()
    report: dict[str, Any] = {
        "ticker": args.ticker,
        "side": side,
        "price_cents": args.price,
        "max_cost_cents": args.max_cost,
        "summary": {},
        "checks": [],
        "blockers": [],
        "ready_for_first_live_order": False,
    }

    try:
        candidate_row = _find_candidate_row(args.ticker, side)
        candidate = (candidate_row or {}).get("candidate") or {}

        def add_check(name: str, ok: bool, detail: str) -> None:
            report["checks"].append({"name": name, "ok": ok, "detail": detail})
            if not ok:
                report["blockers"].append(name)

        env_ok = settings.kalshi_env == "prod"
        add_check("prod_env", env_ok, f"env={settings.kalshi_env}")

        creds_ok = client.is_authenticated()
        add_check("credentials_configured", creds_ok, "authenticated" if creds_ok else "missing credentials")
        if not creds_ok:
            report["summary"]["candidate_found"] = bool(candidate_row)
            print_report(report)
            return 1

        allowlist = settings.live_order_allowlist_ticker.strip()
        allowlist_ok = bool(allowlist) and allowlist == args.ticker
        add_check("allowlisted_ticker", allowlist_ok, f"configured={allowlist or '<blank>'}")

        submit_disabled_ok = not settings.live_order_submit_enabled
        add_check("submit_disabled_for_preview", submit_disabled_ok, f"submit_enabled={settings.live_order_submit_enabled}")

        cost_ok = args.max_cost <= settings.live_order_max_cost_cents
        add_check("max_cost_within_cap", cost_ok, f"requested={args.max_cost} cap={settings.live_order_max_cost_cents}")

        price_ok = 1 <= args.price <= 99
        add_check("price_in_valid_range", price_ok, f"price={args.price}")

        candidate_found = candidate_row is not None
        report["summary"]["candidate_found"] = candidate_found
        add_check(
            "candidate_present_in_assisted_queue",
            candidate_found,
            "recent candidate found" if candidate_found else "ticker not found in recent assisted queue",
        )

        if candidate_found:
            exec_ok = bool(candidate.get("executable"))
            add_check(
                "candidate_marked_executable",
                exec_ok,
                f"edge={_safe_float(candidate.get('edge_bps')):+.0f}bps conf={_safe_float(candidate.get('confidence')):.2f} xq={_safe_float(candidate.get('execution_quality_score')):.2f}",
            )
        else:
            add_check("candidate_marked_executable", False, "no candidate context available")

        if candidate_found:
            preview_promotion = promotion_status(candidate, tradeable_now=False)
            promotion_ok = _safe_float(candidate.get("edge_bps")) >= settings.live_assist_min_edge_bps
            add_check(
                "candidate_edge_meets_live_minimum",
                promotion_ok,
                (
                    f"edge={_safe_float(candidate.get('edge_bps')):+.0f}bps "
                    f"min_edge={settings.live_assist_min_edge_bps:.0f}bps "
                    f"promo_blockers={','.join(preview_promotion.get('blockers') or [])}"
                ),
            )
        else:
            add_check(
                "candidate_edge_meets_live_minimum",
                False,
                f"min_edge={settings.live_assist_min_edge_bps:.0f}bps no candidate context available",
            )

        try:
            balance = client.get_balance()
            positions = client.get_positions()
            orders = client.get_orders(limit=100)
            risk_report = risk.assess(
                ticker=args.ticker,
                planned_max_cost_cents=args.max_cost,
                balance_payload=balance,
                positions_payload=positions,
                orders_payload=orders,
                auto_halt_on_reconcile_mismatch=settings.live_auto_halt_on_reconcile_mismatch,
            )
            risk_ok = bool(risk_report.get("ok"))
            summary = risk_report.get("summary") or {}
            add_check(
                "live_risk_rails",
                risk_ok,
                (
                    f"balance=${_safe_float(summary.get('balance_dollars')):.2f} "
                    f"orders_last_hour={int(summary.get('orders_last_hour') or 0)} "
                    f"open_orders={int(summary.get('open_like_orders') or 0)} "
                    f"daily_loss=${_safe_float(summary.get('daily_loss_dollars')):.2f}"
                ),
            )
        except httpx.HTTPError as exc:
            add_check("live_risk_rails", False, f"risk inputs unavailable: {exc}")
            balance = {}
            positions = {}
            orders = {}

        try:
            websocket_report = __import__("asyncio").run(check_websocket())
            websocket_ok = bool(websocket_report.get("ok"))
            add_check("websocket_health", websocket_ok, websocket_report.get("message_type") or websocket_report.get("error") or "unknown")
        except Exception as exc:
            add_check("websocket_health", False, str(exc))

        try:
            market = client.get_market(args.ticker)
            orderbook = client.get_market_orderbook(args.ticker)
            book_summary = summarize_orderbook(orderbook)
            side_summary = side_tradeability_summary(book_summary, side=side)
        except httpx.HTTPError as exc:
            market = {}
            book_summary = {}
            side_summary = {"tradeable": False}
            add_check("market_fetch", False, str(exc))
        else:
            add_check(
                "market_fetch",
                True,
                f"status={market.get('status')} bid={_safe_float(market.get('yes_bid') or market.get('yes_bid_dollars')):.3f} ask={_safe_float(market.get('yes_ask') or market.get('yes_ask_dollars')):.3f}",
            )

        add_check(
            "same_side_exit_exists",
            _safe_float(side_summary.get("exit_price")) > 0 and _safe_float(side_summary.get("exit_size")) > 0,
            (
                f"exit={_safe_float(side_summary.get('exit_price')):.3f} "
                f"exit_sz={_safe_float(side_summary.get('exit_size')):.0f}"
            ),
        )
        add_check(
            "bid_support_positive",
            _safe_float(side_summary.get("bid_support_ratio")) > 0,
            f"bid_support={_safe_float(side_summary.get('bid_support_ratio')):.2f}",
        )
        add_check(
            "entry_and_exit_depth_present",
            _safe_float(side_summary.get("entry_depth")) > 0 and _safe_float(side_summary.get("exit_depth")) > 0,
            (
                f"entry_depth={_safe_float(side_summary.get('entry_depth')):.0f} "
                f"exit_depth={_safe_float(side_summary.get('exit_depth')):.0f}"
            ),
        )
        add_check(
            "orderbook_tradeable_now",
            bool(side_summary.get("tradeable")),
            (
                f"entry={_safe_float(side_summary.get('entry_price')):.3f} "
                f"exit={_safe_float(side_summary.get('exit_price')):.3f} "
                f"entry_sz={_safe_float(side_summary.get('entry_size')):.0f} "
                f"exit_sz={_safe_float(side_summary.get('exit_size')):.0f}"
            ),
        )

        report["summary"] = {
            "candidate_found": candidate_found,
            "edge_bps": _safe_float(candidate.get("edge_bps")),
            "confidence": _safe_float(candidate.get("confidence")),
            "execution_quality_score": _safe_float(candidate.get("execution_quality_score")),
            "tradeable_now": bool(side_summary.get("tradeable")),
            "entry_price": _safe_float(side_summary.get("entry_price")),
            "exit_price": _safe_float(side_summary.get("exit_price")),
            "entry_size": _safe_float(side_summary.get("entry_size")),
            "exit_size": _safe_float(side_summary.get("exit_size")),
            "bid_support_ratio": _safe_float(side_summary.get("bid_support_ratio")),
            "market_status": str(market.get("status") or ""),
        }
        report["ready_for_first_live_order"] = all(check["ok"] for check in report["checks"])
        print_report(report)
        return 0 if report["ready_for_first_live_order"] else 1
    finally:
        client.close()


def print_report(report: dict[str, Any]) -> None:
    print("First live order checklist")
    print(f"Ticker: {report.get('ticker')}")
    print(f"Side  : {str(report.get('side') or '').upper()}")
    print(f"Price : {int(report.get('price_cents') or 0)}c")
    print(f"Max   : {int(report.get('max_cost_cents') or 0)}c")
    print()

    summary = report.get("summary") or {}
    print("Summary")
    print(
        f"  candidate_found={summary.get('candidate_found')} "
        f"tradeable_now={summary.get('tradeable_now')} "
        f"edge={_safe_float(summary.get('edge_bps')):+.0f}bps "
        f"conf={_safe_float(summary.get('confidence')):.2f} "
        f"xq={_safe_float(summary.get('execution_quality_score')):.2f}"
    )
    print(
        f"  entry={_safe_float(summary.get('entry_price')):.3f} "
        f"exit={_safe_float(summary.get('exit_price')):.3f} "
        f"entry_sz={_safe_float(summary.get('entry_size')):.0f} "
        f"exit_sz={_safe_float(summary.get('exit_size')):.0f} "
        f"bid_support={_safe_float(summary.get('bid_support_ratio')):.2f}"
    )
    print()

    print("Checks")
    for check in report.get("checks") or []:
        print(f"  [{_status(bool(check.get('ok')))}] {check.get('name')}: {check.get('detail')}")
    print()

    blockers = list(report.get("blockers") or [])
    if blockers:
        print("Blockers")
        for blocker in blockers:
            print(f"  - {blocker}")
    else:
        print("Blockers")
        print("  none")
    print()

    print(
        "Decision"
        f"\n  ready_for_first_live_order={'yes' if report.get('ready_for_first_live_order') else 'no'}"
    )


if __name__ == "__main__":
    raise SystemExit(main())
