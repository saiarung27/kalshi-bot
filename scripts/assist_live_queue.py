#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from repo_bootstrap import bootstrap_repo_python

bootstrap_repo_python(Path(__file__).resolve().parents[1])

import httpx

from kalshi_bot.clients.rest import KalshiRestClient
from kalshi_bot.config import settings
from kalshi_bot.live_assist import candidate_queue_score, load_assisted_queue, promotion_status
from kalshi_bot.live_risk import LiveRiskManager
from kalshi_bot.observe_memory import ObserveLiquidityMemory, summarize_memory_entry
from kalshi_bot.orderbook import summarize_orderbook
from kalshi_bot.signal_journal import build_signal_id, record_signal_event
from kalshi_bot.utils.persistence import append_jsonl


ROOT = Path(__file__).resolve().parents[1]


def suggested_yes_price(candidate: dict, market: dict) -> int:
    ask = float(candidate.get("entry_price") or candidate.get("yes_ask") or market.get("yes_ask") or market.get("yes_ask_dollars") or 0.0)
    if ask <= 0:
        ask = float(candidate.get("last_price") or market.get("last_price") or market.get("last_price_dollars") or 1.0)
    cents = int(round(ask * 100.0))
    return max(1, min(99, cents))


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

    entry_size_score = min(1.0, entry_size / max(settings.live_assist_min_top_book_contracts, 1.0))
    exit_size_score = min(1.0, exit_size / max(settings.live_assist_min_top_book_contracts, 1.0))
    entry_depth_score = min(1.0, entry_depth / max(settings.live_assist_min_depth_contracts, 1.0))
    exit_depth_score = min(1.0, exit_depth / max(settings.live_assist_min_depth_contracts, 1.0))
    tradeable = bool(
        entry_price > 0
        and exit_price > 0
        and entry_size >= settings.live_assist_min_top_book_contracts
        and exit_size >= settings.live_assist_min_top_book_contracts
        and entry_depth >= settings.live_assist_min_depth_contracts
        and exit_depth >= settings.live_assist_min_depth_contracts
        and bid_support_ratio >= settings.observe_execution_min_bid_ratio
    )
    tradeable_score = (
        (25.0 if tradeable else 0.0)
        + (bid_support_ratio * 25.0)
        + (entry_size_score * 15.0)
        + (exit_size_score * 20.0)
        + (entry_depth_score * 10.0)
        + (exit_depth_score * 15.0)
    )
    return {
        "side": side,
        "entry_price": round(entry_price, 4),
        "exit_price": round(exit_price, 4),
        "entry_size": round(entry_size, 2),
        "exit_size": round(exit_size, 2),
        "entry_depth_contracts": round(entry_depth, 2),
        "exit_depth_contracts": round(exit_depth, 2),
        "bid_support_ratio": round(bid_support_ratio, 4),
        "tradeable": tradeable,
        "tradeable_score": round(tradeable_score, 2),
    }


def run_live_order_readiness(ticker: str, *, side: str, price: int, max_cost: int) -> dict:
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
        return {"ready_for_live_small_order_preview": False, "parse_error": output}


def risk_gate_status(risk_report: dict[str, Any]) -> dict[str, Any]:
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
    return {
        "eligible": bool(risk_report.get("ok")) and not blockers,
        "blockers": blockers,
        "reconcile_ok": bool(checks.get("reconcile", {}).get("ok")),
        "reconcile_mismatch_count": int(checks.get("reconcile", {}).get("mismatch_count") or 0),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Operator queue for assisted live candidate review")
    parser.add_argument("--top", type=int, default=5, help="Number of candidates to show")
    parser.add_argument(
        "--minutes",
        type=int,
        default=settings.live_assist_queue_window_minutes,
        help="Recent observe window to inspect",
    )
    parser.add_argument(
        "--max-cost",
        type=int,
        default=settings.live_order_max_cost_cents,
        help="Planned max cost in cents for readiness checks",
    )
    parser.add_argument(
        "--preview-top",
        type=int,
        default=0,
        help="If set, also run a live preview for the top N queue entries",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the enriched queue as JSON instead of prose",
    )
    parser.add_argument(
        "--include-untradeable",
        action="store_true",
        help="Include candidates whose live orderbook still looks untradeable",
    )
    parser.add_argument(
        "--include-readiness-blocked",
        action="store_true",
        help="Include candidates blocked by account-level live readiness or reconcile/risk gates",
    )
    return parser


def enrich_queue(
    rows: list[dict],
    *,
    top: int,
    max_cost: int,
    preview_top: int,
    minutes: int,
    include_untradeable: bool,
    include_readiness_blocked: bool,
) -> list[dict]:
    client = KalshiRestClient()
    risk = LiveRiskManager()
    memory = ObserveLiquidityMemory()
    enriched: list[dict] = []
    try:
        balance = client.get_balance() if client.is_authenticated() else {}
        positions = client.get_positions() if client.is_authenticated() else {}
        orders = client.get_orders(limit=100) if client.is_authenticated() else {}
        global_risk_report = risk.assess(
            planned_max_cost_cents=max_cost,
            balance_payload=balance,
            positions_payload=positions,
            orders_payload=orders,
            auto_halt_on_reconcile_mismatch=settings.live_auto_halt_on_reconcile_mismatch,
        )
        global_risk_gate = risk_gate_status(global_risk_report)
        for index, row in enumerate(rows, start=1):
            candidate = row["candidate"]
            ticker = row["ticker"]
            trade_side = str(candidate.get("trade_side") or "yes").lower()
            market_summary: dict[str, Any] = {}
            book_summary: dict[str, Any] = {}
            fetch_error = ""
            try:
                market = client.get_market(ticker)
                orderbook = client.get_market_orderbook(ticker)
                market_summary = {
                    "status": market.get("status"),
                    "yes_bid_dollars": market.get("yes_bid") or market.get("yes_bid_dollars"),
                    "yes_ask_dollars": market.get("yes_ask") or market.get("yes_ask_dollars"),
                    "last_price_dollars": market.get("last_price") or market.get("last_price_dollars"),
                }
                book_summary = summarize_orderbook(orderbook)
            except (httpx.HTTPError, RuntimeError) as exc:
                fetch_error = str(exc)

            price = suggested_yes_price(candidate, market_summary)
            side_summary = side_tradeability_summary(book_summary, side=trade_side) if book_summary else {}
            risk_report = risk.assess(
                ticker=ticker,
                planned_max_cost_cents=max_cost,
                balance_payload=balance,
                positions_payload=positions,
                orders_payload=orders,
                auto_halt_on_reconcile_mismatch=settings.live_auto_halt_on_reconcile_mismatch,
            )
            risk_gate = risk_gate_status(risk_report)
            readiness = {}
            if preview_top > 0 and index <= preview_top:
                readiness = run_live_order_readiness(ticker, side=trade_side, price=price, max_cost=max_cost)

            preview_command = ""
            submit_command = ""
            preview_command = (
                f"./.venv/bin/python scripts/live_small_order.py --ticker {ticker} "
                f"--side {trade_side} --price {price} --max-cost {max_cost}"
            )
            submit_command = f"{preview_command} --submit"
            signal_id = build_signal_id(
                ticker,
                row.get("source", ""),
                row.get("queue_score", 0.0),
                candidate.get("edge_bps", 0.0),
                candidate.get("confidence", 0.0),
                minutes,
            )
            event_key = memory.event_key_for_ticker(ticker)
            market_memory = summarize_memory_entry(memory.get_market_entry(ticker, side=trade_side))
            event_memory = summarize_memory_entry(memory.get_event_entry(event_key, side=trade_side))
            promotion = promotion_status(
                candidate,
                tradeable_now=bool(side_summary.get("tradeable")),
                memory=memory,
            )
            history_gate = promotion.get("history") or {}
            enriched_row = {
                **row,
                "signal_id": signal_id,
                "suggested_price": price,
                "market_summary": market_summary,
                "orderbook_summary": book_summary,
                "side_tradeability": side_summary,
                "tradeable_now": bool(side_summary.get("tradeable")),
                "tradeable_score": float(side_summary.get("tradeable_score", 0.0) or 0.0),
                "market_memory": market_memory,
                "event_memory": event_memory,
                "execution_history": history_gate,
                "promotion": promotion,
                "risk": risk_report,
                "risk_gate": risk_gate,
                "global_risk": global_risk_report,
                "global_risk_gate": global_risk_gate,
                "fetch_error": fetch_error,
                "readiness": readiness,
                "preview_command": preview_command,
                "submit_command": submit_command,
            }
            enriched_row["live_capable_now"] = bool(promotion.get("live_capable_now") and risk_gate.get("eligible"))
            enriched_row["suppressed_by_live_readiness"] = bool(not global_risk_gate.get("eligible"))
            enriched_row["live_gate_blockers"] = [
                *list(promotion.get("blockers") or []),
                *[f"global_risk:{name}" for name in global_risk_gate.get("blockers", [])],
                *[f"risk:{name}" for name in risk_gate.get("blockers", [])],
            ]
            if enriched_row["suppressed_by_live_readiness"] and not include_readiness_blocked:
                continue
            if settings.live_assist_only_tradeable and not include_untradeable and not enriched_row["tradeable_now"]:
                continue
            enriched.append(enriched_row)
            record_signal_event(
                stage="assist_queue_candidate",
                ticker=ticker,
                signal_id=signal_id,
                candidate=candidate,
                signal_context={
                    "queue_score": row.get("queue_score"),
                    "source": row.get("source"),
                    "regime": row.get("regime"),
                    "trade_side": trade_side,
                    "appearances": row.get("appearances"),
                    "improving_hits": row.get("improving_hits"),
                    "latest_trend_score": row.get("latest_trend_score"),
                    "alert_reasons": row.get("alert_reasons", []),
                    "minutes": minutes,
                    "tradeable_now": bool(side_summary.get("tradeable")),
                    "tradeable_score": float(side_summary.get("tradeable_score", 0.0) or 0.0),
                    "market_memory_score": market_memory.get("effective_score", 0.0),
                    "event_memory_score": event_memory.get("effective_score", 0.0),
                    "event_tradable_family_score": event_memory.get("tradable_family_score", 0.0),
                    "event_memory_trust": event_memory.get("trust_label", "neutral"),
                    "execution_history_eligible": bool(history_gate.get("eligible")),
                    "execution_history_reason": str(history_gate.get("reason") or ""),
                    "execution_history_samples": int(history_gate.get("sample_count", 0) or 0),
                    "promotion_distance": float(promotion.get("distance", 0.0) or 0.0),
                    "promotion_blockers": list(promotion.get("blockers") or []),
                    "risk_gate_eligible": bool(risk_gate.get("eligible")),
                    "risk_gate_blockers": list(risk_gate.get("blockers") or []),
                    "global_risk_gate_eligible": bool(global_risk_gate.get("eligible")),
                    "global_risk_gate_blockers": list(global_risk_gate.get("blockers") or []),
                    "reconcile_ok": bool(risk_gate.get("reconcile_ok")),
                    "reconcile_mismatch_count": int(risk_gate.get("reconcile_mismatch_count", 0) or 0),
                    "suppressed_by_live_readiness": bool(enriched_row["suppressed_by_live_readiness"]),
                    "live_capable_now": bool(enriched_row["live_capable_now"]),
                },
                market_summary=market_summary,
                orderbook_summary=book_summary,
                risk_summary=risk_report,
                readiness_summary=readiness,
                order_request={
                    "ticker": ticker,
                    "trade_side": trade_side,
                    "price": price,
                    "max_cost": max_cost,
                    "tradeable_score": float(side_summary.get("tradeable_score", 0.0) or 0.0),
                    "preview_command": preview_command,
                    "submit_command": submit_command,
                },
                notes="assisted_queue_candidate_snapshot",
            )
        enriched.sort(
            key=lambda row: (
                not row.get("live_capable_now"),
                float((row.get("promotion") or {}).get("distance", 999.0) or 999.0),
                bool(row.get("suppressed_by_live_readiness")),
                not (row.get("risk_gate") or {}).get("eligible"),
                not row.get("tradeable_now"),
                -float(row.get("tradeable_score", 0.0) or 0.0),
                -float(candidate_queue_score(row.get("candidate", {}), memory=memory) or 0.0),
                -float((row.get("candidate", {}) or {}).get("edge_bps", 0.0) or 0.0),
            )
        )
        enriched = enriched[: max(1, top)]
        append_jsonl(
            str(settings.live_assist_queue_log_file),
            {
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                "minutes": minutes,
                "requested_top": len(rows),
                "include_untradeable": include_untradeable,
                "include_readiness_blocked": include_readiness_blocked,
                "global_risk_gate": global_risk_gate,
                "queue": enriched,
            },
        )
        return enriched
    finally:
        client.close()


def format_candidate_line(row: dict) -> str:
    candidate = row["candidate"]
    return (
        f"{row['ticker']} score={row['queue_score']:+.1f} "
        f"side={str(candidate.get('trade_side', 'yes')).upper()} "
        f"edge={float(candidate.get('edge_bps', 0.0) or 0.0):+.0f}bps "
        f"conf={float(candidate.get('confidence', 0.0) or 0.0):.2f} "
        f"xq={float(candidate.get('execution_quality_score', 0.0) or 0.0):.2f} "
        f"exec={'yes' if candidate.get('executable') else 'no'} "
        f"tradeable={'yes' if row.get('tradeable_now') else 'no'} "
        f"ready={'yes' if not row.get('suppressed_by_live_readiness') else 'no'} "
        f"live_capable={'yes' if row.get('live_capable_now') else 'no'}"
    )


def print_queue(
    rows: list[dict],
    *,
    max_cost: int,
    minutes: int,
    include_untradeable: bool,
    include_readiness_blocked: bool,
) -> None:
    print(f"Assisted live queue from last {minutes}m")
    print(f"Source: {settings.observe_delta_log_file}")
    print(f"Planned max cost: ${max_cost / 100.0:.2f}")
    effective_tradeable_only = settings.live_assist_only_tradeable and not include_untradeable
    print(f"Tradeable only: {effective_tradeable_only}")
    print(f"Include readiness-blocked: {include_readiness_blocked}")
    print()
    if not rows:
        print("No recent tradeable candidates available for assisted live review.")
        return
    for index, row in enumerate(rows, start=1):
        candidate = row["candidate"]
        print(f"{index}. {format_candidate_line(row)}")
        print(
            f"   signal_id={row.get('signal_id','')} regime={row.get('regime','')} source={row.get('source','')} "
            f"appearances={row.get('appearances',0)} improving_hits={row.get('improving_hits',0)} "
            f"trend={row.get('latest_trend_score',0.0):.1f}"
        )
        event_memory = row.get("event_memory") or {}
        market_memory = row.get("market_memory") or {}
        print(
            f"   memory event={event_memory.get('trust_label','neutral')} "
            f"event_score={float(event_memory.get('effective_score', 0.0) or 0.0):.2f} "
            f"family_score={float(event_memory.get('tradable_family_score', 0.0) or 0.0):.2f} "
            f"market_score={float(market_memory.get('effective_score', 0.0) or 0.0):.2f} "
            f"blocked={int(event_memory.get('blocked_hits', 0) or 0)} "
            f"previews={int(event_memory.get('preview_hits', 0) or 0)} "
            f"submits={int(event_memory.get('submit_hits', 0) or 0)}"
        )
        history = row.get("execution_history") or {}
        promotion = row.get("promotion") or {}
        print(
            f"   exec_history eligible={history.get('eligible')} "
            f"reason={history.get('reason')} samples={history.get('sample_count')} "
            f"score={float(history.get('effective_score', 0.0) or 0.0):.2f} "
            f"family_score={float(history.get('family_score', 0.0) or 0.0):.2f} "
            f"fills={int(history.get('fills', 0) or 0)} wins={int(history.get('wins', 0) or 0)} "
            f"losses={int(history.get('losses', 0) or 0)}"
        )
        print(
            f"   promotion distance={float(promotion.get('distance', 0.0) or 0.0):.2f} "
            f"blockers={','.join(promotion.get('blockers', []) or [])}"
        )
        risk_gate = row.get("risk_gate") or {}
        print(
            f"   risk_gate eligible={risk_gate.get('eligible')} "
            f"blockers={','.join(risk_gate.get('blockers', []) or []) or 'none'} "
            f"reconcile_ok={risk_gate.get('reconcile_ok')} "
            f"reconcile_mismatches={int(risk_gate.get('reconcile_mismatch_count', 0) or 0)}"
        )
        global_risk_gate = row.get("global_risk_gate") or {}
        print(
            f"   global_risk_gate eligible={global_risk_gate.get('eligible')} "
            f"blockers={','.join(global_risk_gate.get('blockers', []) or []) or 'none'} "
            f"suppressed_by_live_readiness={bool(row.get('suppressed_by_live_readiness'))}"
        )
        print(
            f"entry={float(candidate.get('entry_price', 0.0) or 0.0):.3f} "
            f"exit={float(candidate.get('exit_price', 0.0) or 0.0):.3f} "
            f"side_p={float(candidate.get('side_probability', 0.0) or 0.0):.3f} "
            f"bid_support={float(candidate.get('bid_support_ratio', 0.0) or 0.0):.2f} "
            f"notes={candidate.get('execution_notes','')}"
        )
        if row.get("alert_reasons"):
            print(f"   alerts={','.join(row['alert_reasons'])}")
        if row.get("market_summary"):
            market = row["market_summary"]
            print(
                f"   market status={market.get('status')} "
                f"bid={float(market.get('yes_bid_dollars') or 0.0):.3f} "
                f"ask={float(market.get('yes_ask_dollars') or 0.0):.3f} "
                f"last={float(market.get('last_price_dollars') or 0.0):.3f}"
            )
        if row.get("orderbook_summary"):
            book = row["orderbook_summary"]
            side_book = row.get("side_tradeability") or {}
            print(
                f"   orderbook best_yes_bid={book.get('best_yes_bid')} "
                f"yes_size={book.get('best_yes_bid_size')} "
                f"best_no_bid={book.get('best_no_bid')} no_size={book.get('best_no_bid_size')} "
                f"implied_yes_ask={book.get('implied_yes_ask')} ask_size={book.get('implied_yes_ask_size')} "
                f"spread={book.get('spread')} bid_support={book.get('bid_support_ratio')} "
                f"yes_depth={book.get('yes_depth_contracts')} no_depth={book.get('no_depth_contracts')} "
                f"window={book.get('depth_window_cents')}c "
                f"yes_levels={book.get('yes_levels_count')} no_levels={book.get('no_levels_count')} "
                f"tradeable={'yes' if row.get('tradeable_now') else 'no'}"
            )
            print(
                f"   side_book side={side_book.get('side')} "
                f"entry={side_book.get('entry_price')} exit={side_book.get('exit_price')} "
                f"entry_sz={side_book.get('entry_size')} exit_sz={side_book.get('exit_size')} "
                f"entry_depth={side_book.get('entry_depth_contracts')} exit_depth={side_book.get('exit_depth_contracts')} "
                f"bid_support={side_book.get('bid_support_ratio')} "
                f"tradeable_score={side_book.get('tradeable_score')}"
            )
        if row.get("fetch_error"):
            print(f"   market_fetch_error={row['fetch_error']}")
        risk = row.get("risk", {})
        print(
            f"   risk ok={risk.get('ok')} "
            f"daily_loss=${float(risk.get('summary', {}).get('daily_loss_dollars', 0.0) or 0.0):.2f} "
            f"total_exposure=${float(risk.get('summary', {}).get('total_exposure_dollars', 0.0) or 0.0):.2f}"
        )
        readiness = row.get("readiness") or {}
        if readiness:
            print(
                f"   readiness preview={readiness.get('ready_for_live_small_order_preview')} "
                f"submit={readiness.get('ready_for_live_small_order')}"
            )
        print(f"   preview: {row['preview_command']}")
        print(f"   submit : {row['submit_command']}")
        print()


def main() -> int:
    args = build_parser().parse_args()
    queue = load_assisted_queue(top=max(1, args.top * 10), minutes=max(1, args.minutes))
    enriched = enrich_queue(
        queue,
        top=max(1, args.top),
        max_cost=args.max_cost,
        preview_top=max(0, args.preview_top),
        minutes=max(1, args.minutes),
        include_untradeable=bool(args.include_untradeable),
        include_readiness_blocked=bool(args.include_readiness_blocked),
    )
    if args.json:
        print(json.dumps(enriched, indent=2))
    else:
        print_queue(
            enriched,
            max_cost=args.max_cost,
            minutes=args.minutes,
            include_untradeable=bool(args.include_untradeable),
            include_readiness_blocked=bool(args.include_readiness_blocked),
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
