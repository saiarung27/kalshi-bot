from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from kalshi_bot.clients.rest import KalshiRestClient
from kalshi_bot.config import settings
from kalshi_bot.demo_executor import DemoOrderExecutor
from kalshi_bot.live_assist import filter_recent_rows, load_assisted_queue, load_recent_jsonl, promotion_status
from kalshi_bot.live_risk import LiveRiskManager
from kalshi_bot.live_trade_manager import LiveTradeManager, family_key_for_ticker, parse_iso
from kalshi_bot.microstructure import assess_candidate_microstructure
from kalshi_bot.models import OrderPreviewRequest
from kalshi_bot.observe_memory import ObserveLiquidityMemory
from kalshi_bot.orderbook import summarize_orderbook
from kalshi_bot.signal_journal import build_signal_id, find_recent_signal_for_ticker, load_recent_signal_entries, record_signal_event


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _parse_recorded_at(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _side_tradeability_summary(book: dict[str, Any], *, side: str) -> dict[str, Any]:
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


def _risk_gate_status(risk_report: dict[str, Any]) -> tuple[bool, list[str]]:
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


def _profitability_gate_status(candidate: dict[str, Any], tradeability: dict[str, Any]) -> dict[str, Any]:
    side = str(candidate.get("trade_side") or "yes").lower()
    entry_price = _safe_float(tradeability.get("entry_price")) or _safe_float(candidate.get("entry_price"))
    exit_price = _safe_float(tradeability.get("exit_price")) or _safe_float(candidate.get("exit_price"))
    if entry_price <= 0:
        return {"ok": False, "blockers": ["profit:no_entry_price"]}

    target_price = _entry_target_price(candidate, entry_price)
    stop_price = _entry_stop_price(candidate, entry_price)
    expected_value_cents = _safe_float(candidate.get("expected_value_per_contract")) * 100.0
    if expected_value_cents <= 0:
        expected_value_cents = _safe_float(candidate.get("edge_bps")) / 100.0

    spread_cents = max(0.0, (entry_price - exit_price) * 100.0) if exit_price > 0 else 99.0
    target_profit_cents = max(0.0, (target_price - entry_price) * 100.0)
    stop_risk_cents = max(0.01, (entry_price - stop_price) * 100.0)
    estimated_cost_cents = spread_cents + max(0.0, settings.live_estimated_round_trip_fee_cents)
    net_edge_cents = expected_value_cents - estimated_cost_cents
    reward_risk = target_profit_cents / stop_risk_cents if stop_risk_cents > 0 else 0.0
    cost_fraction_of_target = (
        estimated_cost_cents / target_profit_cents if target_profit_cents > 0 else 999.0
    )
    microstructure = assess_candidate_microstructure(
        candidate,
        tradeability=tradeability,
        mode="live",
    )

    blockers: list[str] = []
    if not settings.live_profitability_gate_enabled:
        return {
            "ok": True,
            "disabled": True,
            "blockers": [],
            "side": side,
            "entry_price": round(entry_price, 4),
            "exit_price": round(exit_price, 4),
        }
    if spread_cents > settings.live_max_spread_cents:
        blockers.append("profit:spread")
    if net_edge_cents < settings.live_min_net_edge_cents:
        blockers.append("profit:net_edge")
    if reward_risk < settings.live_min_reward_risk:
        blockers.append("profit:reward_risk")
    if cost_fraction_of_target > settings.live_max_cost_fraction_of_target:
        blockers.append("profit:cost_vs_target")
    if not microstructure.get("ok"):
        blockers.extend(str(blocker) for blocker in microstructure.get("blockers") or [])

    return {
        "ok": not blockers,
        "blockers": blockers,
        "side": side,
        "entry_price": round(entry_price, 4),
        "exit_price": round(exit_price, 4),
        "target_price": round(target_price, 4),
        "stop_price": round(stop_price, 4),
        "expected_value_cents": round(expected_value_cents, 3),
        "spread_cents": round(spread_cents, 3),
        "estimated_cost_cents": round(estimated_cost_cents, 3),
        "net_edge_cents": round(net_edge_cents, 3),
        "target_profit_cents": round(target_profit_cents, 3),
        "stop_risk_cents": round(stop_risk_cents, 3),
        "reward_risk": round(reward_risk, 3),
        "cost_fraction_of_target": round(cost_fraction_of_target, 3),
        "microstructure": microstructure,
        "thresholds": {
            "min_net_edge_cents": settings.live_min_net_edge_cents,
            "max_spread_cents": settings.live_max_spread_cents,
            "min_reward_risk": settings.live_min_reward_risk,
            "max_cost_fraction_of_target": settings.live_max_cost_fraction_of_target,
            "estimated_round_trip_fee_cents": settings.live_estimated_round_trip_fee_cents,
        },
    }


def _startup_readiness_snapshot() -> dict[str, Any]:
    client = KalshiRestClient()
    risk = LiveRiskManager()
    try:
        if not client.is_authenticated():
            return {
                "ok": False,
                "ready_for_live_trading": False,
                "error": "credentials_not_configured",
            }
        balance = client.get_balance()
        positions = client.get_positions()
        orders = client.get_orders(limit=100)
        risk_report = risk.assess(
            balance_payload=balance,
            positions_payload=positions,
            orders_payload=orders,
            auto_halt_on_reconcile_mismatch=settings.live_auto_halt_on_reconcile_mismatch,
        )
        risk_ok, blockers = _risk_gate_status(risk_report)
        checks = risk_report.get("checks") or {}
        summary = risk_report.get("summary") or {}
        return {
            "ok": True,
            "ready_for_live_trading": bool(risk_ok and settings.kalshi_env == "prod"),
            "risk_ok": risk_ok,
            "blockers": blockers,
            "kill_switch_enabled": bool(checks.get("kill_switch", {}).get("enabled")),
            "kill_switch_reason": str(checks.get("kill_switch", {}).get("reason") or ""),
            "orders_last_hour": int(summary.get("orders_last_hour") or 0),
            "reconcile_mismatch_count": int(summary.get("reconcile_mismatch_count") or 0),
            "open_positions": int(summary.get("open_positions") or 0),
            "open_orders": int(summary.get("open_like_orders") or 0),
            "balance_dollars": round(_safe_float(summary.get("balance_dollars")), 2),
            "daily_loss_dollars": round(_safe_float(summary.get("daily_loss_dollars")), 2),
        }
    finally:
        client.close()


def _recent_observe_context(*, minutes: int) -> dict[str, Any]:
    all_runs = load_recent_jsonl(settings.observe_log_file, limit=20)
    all_near_miss_rows = load_recent_jsonl(settings.observe_near_miss_log_file, limit=20)
    runs = filter_recent_rows(all_runs, minutes)
    near_miss_rows = filter_recent_rows(all_near_miss_rows, minutes)
    latest_run = runs[-1] if runs else (all_runs[-1] if all_runs else {})
    latest_near_miss = near_miss_rows[-1] if near_miss_rows else (all_near_miss_rows[-1] if all_near_miss_rows else {})
    themes = latest_run.get("screen_reason_counts") or latest_near_miss.get("reason_counts") or {}
    near_misses = latest_near_miss.get("near_misses") or []
    return {
        "observe_seen": bool(all_runs or all_near_miss_rows),
        "within_window": bool(runs or near_miss_rows),
        "latest_cycle": latest_run.get("cycle") or latest_near_miss.get("cycle") or 0,
        "candidate_count": int(latest_run.get("candidate_count") or 0),
        "tradeable_count": int(latest_run.get("tradeable_count") or 0),
        "themes": themes if isinstance(themes, dict) else {},
        "near_misses": near_misses if isinstance(near_misses, list) else [],
    }


def _suggest_price_cents(candidate: dict[str, Any], tradeability: dict[str, Any], market: dict[str, Any]) -> int:
    price = _safe_float(tradeability.get("entry_price"))
    if price <= 0:
        price = _safe_float(candidate.get("entry_price"))
    if price <= 0:
        price = _safe_float(market.get("yes_ask") or market.get("yes_ask_dollars") or market.get("last_price") or market.get("last_price_dollars"))
    cents = int(round(price * 100.0))
    return max(1, min(99, cents))


def _recently_submitted_tickers(minutes: int) -> set[str]:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=max(1, minutes))
    tickers: set[str] = set()
    for row in load_recent_signal_entries(limit=500):
        if str(row.get("stage") or "") != "live_order_submitted":
            continue
        recorded_at = _parse_recorded_at(row.get("recorded_at"))
        if recorded_at is None or recorded_at < cutoff:
            continue
        ticker = str(row.get("ticker") or "").strip()
        if ticker:
            tickers.add(ticker)
    return tickers


def _entry_target_price(candidate: dict[str, Any], entry_price: float) -> float:
    target = _safe_float(candidate.get("target_exit_price"))
    if target > 0:
        return round(target, 4)
    return round(entry_price * (1.0 + max(0.0, settings.live_profit_take_pct)), 4)


def _entry_stop_price(candidate: dict[str, Any], entry_price: float) -> float:
    stop = _safe_float(candidate.get("stop_loss_price"))
    if stop > 0:
        return round(stop, 4)
    return round(max(0.01, entry_price * (1.0 - max(0.0, settings.live_stop_loss_pct))), 4)


def _mark_price_from_tradeability(tradeability: dict[str, Any]) -> float:
    return _safe_float(tradeability.get("exit_price"))


def _exit_decision(trade: dict[str, Any], *, mark_price: float) -> tuple[str, str]:
    entry_price = max(0.01, _safe_float(trade.get("entry_price")))
    target_price = _safe_float(trade.get("target_price"))
    stop_price = _safe_float(trade.get("stop_price"))
    opened_at = parse_iso(trade.get("opened_at"))
    hold_minutes = 0.0
    if opened_at is not None:
        hold_minutes = max(0.0, (datetime.now(timezone.utc) - opened_at).total_seconds() / 60.0)
    pnl_pct = ((mark_price - entry_price) / entry_price) if mark_price > 0 else 0.0
    if target_price > 0 and mark_price >= target_price:
        return "close", "profit_take"
    if pnl_pct >= settings.live_profit_take_pct:
        return "close", "profit_take"
    if stop_price > 0 and mark_price <= stop_price:
        return "close", "stop_loss"
    if pnl_pct <= -settings.live_stop_loss_pct:
        return "close", "stop_loss"
    if int(trade.get("max_hold_minutes") or 0) > 0 and hold_minutes >= int(trade.get("max_hold_minutes") or 0):
        return "close", "max_hold_minutes"
    return "hold", "within_thresholds"


def _build_exit_request(*, trade: dict[str, Any], mark_price: float) -> OrderPreviewRequest:
    price_cents = max(1, min(99, int(round(mark_price * 100.0))))
    return OrderPreviewRequest(
        ticker=str(trade.get("ticker") or ""),
        side=str(trade.get("side") or "yes").lower(),
        action="sell",
        count=max(1, int(trade.get("contracts") or 1)),
        yes_price=price_cents,
        max_cost=0,
        time_in_force="immediate_or_cancel",
        idempotency_key=f"live-exit-{trade.get('ticker','')}",
        signal_id=str(trade.get("signal_id") or ""),
    )


def select_live_candidate(manager: LiveTradeManager) -> dict[str, Any] | None:
    client = KalshiRestClient()
    risk = LiveRiskManager()
    recent_tickers = _recently_submitted_tickers(settings.live_autonomous_candidate_cooldown_minutes)
    blocked_tickers = set(recent_tickers) | {trade.ticker for trade in manager.active_trades()} | set(manager.active_cooldowns().keys())
    diagnostics: dict[str, Any] = {
        "queue_rows": 0,
        "blocked_recent_or_active": 0,
        "book_fetch_failed": 0,
        "promotion_blocked": 0,
        "risk_blocked": 0,
        "profit_blocked": 0,
        "family_cooldown_blocked": 0,
        "eligible_candidates": 0,
        "top_blockers": {},
        "blocked_examples": [],
        "queue_examples": [],
    }
    try:
        queue_rows = load_assisted_queue(
            top=max(1, settings.live_autonomous_queue_top * 10),
            minutes=settings.live_assist_queue_window_minutes,
        )
        diagnostics["queue_rows"] = len(queue_rows)
        diagnostics["queue_examples"] = [
            {
                "ticker": str(row.get("ticker") or ""),
                "side": str((row.get("candidate") or {}).get("trade_side") or "yes").lower(),
                "edge_bps": _safe_float((row.get("candidate") or {}).get("edge_bps")),
                "confidence": _safe_float((row.get("candidate") or {}).get("confidence")),
                "queue_score": _safe_float(row.get("queue_score")),
                "source": str(row.get("source") or ""),
            }
            for row in queue_rows[:3]
            if str(row.get("ticker") or "")
        ]
        if not queue_rows:
            return {"selected": None, "diagnostics": diagnostics}

        balance = client.get_balance() if client.is_authenticated() else {}
        positions = client.get_positions() if client.is_authenticated() else {}
        orders = client.get_orders(limit=100) if client.is_authenticated() else {}

        candidates: list[dict[str, Any]] = []
        blocker_counts: dict[str, int] = {}
        blocked_examples: list[dict[str, Any]] = []
        allowlist_ticker = settings.live_order_allowlist_ticker.strip()
        for row in queue_rows:
            candidate = row.get("candidate") or {}
            ticker = str(row.get("ticker") or "")
            if not ticker or ticker in blocked_tickers or manager.is_in_cooldown(ticker):
                diagnostics["blocked_recent_or_active"] += 1
                continue
            if manager.is_family_in_cooldown(ticker):
                diagnostics["family_cooldown_blocked"] += 1
                family = family_key_for_ticker(ticker)
                blocker_counts[f"family_cooldown:{family}"] = blocker_counts.get(f"family_cooldown:{family}", 0) + 1
                if len(blocked_examples) < 3:
                    blocked_examples.append(
                        {
                            "ticker": ticker,
                            "side": str(candidate.get("trade_side") or "yes").lower(),
                            "edge_bps": _safe_float(candidate.get("edge_bps")),
                            "confidence": _safe_float(candidate.get("confidence")),
                            "blockers": [f"family_cooldown:{family}"],
                        }
                    )
                continue
            if allowlist_ticker and ticker != allowlist_ticker:
                diagnostics["promotion_blocked"] += 1
                blocker_counts["allowlist"] = blocker_counts.get("allowlist", 0) + 1
                if len(blocked_examples) < 3:
                    blocked_examples.append(
                        {
                            "ticker": ticker,
                            "side": str(candidate.get("trade_side") or "yes").lower(),
                            "edge_bps": _safe_float(candidate.get("edge_bps")),
                            "confidence": _safe_float(candidate.get("confidence")),
                            "blockers": ["allowlist"],
                        }
                    )
                continue
            side = str(candidate.get("trade_side") or "yes").lower()
            try:
                market = client.get_market(ticker)
                orderbook = client.get_market_orderbook(ticker)
            except (httpx.HTTPError, RuntimeError):
                diagnostics["book_fetch_failed"] += 1
                continue
            tradeability = _side_tradeability_summary(summarize_orderbook(orderbook), side=side)
            promotion = promotion_status(candidate, tradeable_now=bool(tradeability.get("tradeable")))
            risk_report = risk.assess(
                ticker=ticker,
                planned_max_cost_cents=settings.live_order_max_cost_cents,
                balance_payload=balance,
                positions_payload=positions,
                orders_payload=orders,
                auto_halt_on_reconcile_mismatch=settings.live_auto_halt_on_reconcile_mismatch,
            )
            risk_ok, risk_blockers = _risk_gate_status(risk_report)
            profit_gate = _profitability_gate_status(candidate, tradeability)
            if not bool(promotion.get("live_capable_now")):
                diagnostics["promotion_blocked"] += 1
                for blocker in list(promotion.get("blockers") or []):
                    blocker_counts[blocker] = blocker_counts.get(blocker, 0) + 1
                if len(blocked_examples) < 3:
                    blocked_examples.append(
                        {
                            "ticker": ticker,
                            "side": side,
                            "edge_bps": _safe_float(candidate.get("edge_bps")),
                            "confidence": _safe_float(candidate.get("confidence")),
                            "blockers": list(promotion.get("blockers") or []),
                        }
                    )
                continue
            if not bool(profit_gate.get("ok")):
                diagnostics["profit_blocked"] += 1
                for blocker in list(profit_gate.get("blockers") or []):
                    blocker_counts[blocker] = blocker_counts.get(blocker, 0) + 1
                if len(blocked_examples) < 3:
                    blocked_examples.append(
                        {
                            "ticker": ticker,
                            "side": side,
                            "edge_bps": _safe_float(candidate.get("edge_bps")),
                            "confidence": _safe_float(candidate.get("confidence")),
                            "blockers": list(profit_gate.get("blockers") or []),
                            "profitability": profit_gate,
                        }
                    )
                continue
            if not risk_ok:
                diagnostics["risk_blocked"] += 1
                for blocker in risk_blockers:
                    blocker_key = f"risk:{blocker}"
                    blocker_counts[blocker_key] = blocker_counts.get(blocker_key, 0) + 1
                if len(blocked_examples) < 3:
                    blocked_examples.append(
                        {
                            "ticker": ticker,
                            "side": side,
                            "edge_bps": _safe_float(candidate.get("edge_bps")),
                            "confidence": _safe_float(candidate.get("confidence")),
                            "blockers": [f"risk:{name}" for name in risk_blockers],
                        }
                    )
                continue
            candidates.append(
                {
                    "ticker": ticker,
                    "candidate": candidate,
                    "side": side,
                    "market": market,
                    "orderbook": orderbook,
                    "tradeability": tradeability,
                    "promotion": promotion,
                    "risk_report": risk_report,
                    "risk_blockers": risk_blockers,
                    "profitability": profit_gate,
                    "queue_score": _safe_float(row.get("queue_score")),
                }
            )

        diagnostics["eligible_candidates"] = len(candidates)
        diagnostics["top_blockers"] = dict(
            sorted(blocker_counts.items(), key=lambda item: (-item[1], item[0]))[:3]
        )
        diagnostics["blocked_examples"] = blocked_examples
        if not candidates:
            return {"selected": None, "diagnostics": diagnostics}
        candidates.sort(
            key=lambda row: (
                -_safe_float(row.get("queue_score")),
                -_safe_float((row.get("candidate") or {}).get("confidence")),
                -_safe_float((row.get("candidate") or {}).get("edge_bps")),
            )
        )
        return {"selected": candidates[0], "diagnostics": diagnostics}
    finally:
        client.close()


def manage_live_exits(*, cycle: int, executor: DemoOrderExecutor, manager: LiveTradeManager) -> list[dict[str, Any]]:
    decisions: list[dict[str, Any]] = []
    for trade in manager.summary().get("rows") or []:
        if str(trade.get("status") or "") not in {"open", "pending_exit"}:
            continue
        ticker = str(trade.get("ticker") or "")
        side = str(trade.get("side") or "yes").lower()
        try:
            market = executor.client.get_market(ticker)
            orderbook = executor.client.get_market_orderbook(ticker)
        except (httpx.HTTPError, RuntimeError) as exc:
            decisions.append({"ticker": ticker, "action": "hold", "reason": f"market_fetch_failed:{exc}"})
            continue

        tradeability = _side_tradeability_summary(summarize_orderbook(orderbook), side=side)
        mark_price = _mark_price_from_tradeability(tradeability)
        action, reason = _exit_decision(trade, mark_price=mark_price)
        if mark_price > 0:
            entry_price = max(0.01, _safe_float(trade.get("entry_price")))
            manager.mark_trade(
                ticker=ticker,
                last_mark_price=mark_price,
                unrealized_return_pct=((mark_price - entry_price) / entry_price) * 100.0,
                notes=f"live_exit_scan cycle={cycle}",
            )
        decision = {
            "ticker": ticker,
            "side": side,
            "action": action,
            "reason": reason,
            "mark_price": round(mark_price, 4),
            "entry_price": round(_safe_float(trade.get("entry_price")), 4),
            "contracts": int(trade.get("contracts") or 0),
        }
        decisions.append(decision)
        if action != "close":
            continue
        request = _build_exit_request(trade=trade, mark_price=mark_price)
        preview = executor.preview(request)
        record_signal_event(
            stage="live_exit_preview",
            ticker=ticker,
            signal_id=str(trade.get("signal_id") or ""),
            signal_context={"source": "live_auto", "cycle": cycle, "exit_reason": reason},
            market_summary={
                "ticker": preview["market"].get("ticker"),
                "title": preview["market"].get("title"),
                "status": preview["market"].get("status"),
            },
            orderbook_summary=preview["orderbook"],
            order_request=request.model_dump(),
            order_payload=preview["payload"],
            notes=f"live_auto_exit_preview:{reason}",
        )
        print(
            f"[live-auto] cycle={cycle} exit_candidate={ticker} side={side.upper()} "
            f"reason={reason} entry={_safe_float(trade.get('entry_price')):.3f} mark={mark_price:.3f}"
        )
        if not settings.live_autonomous_submit_enabled or not settings.live_order_submit_enabled:
            continue
        response = executor.submit(request)
        manager.record_exit_submission(
            ticker=ticker,
            exit_order_id=str(response.get("order_id") or (response.get("order") or {}).get("order_id") or ""),
            exit_client_order_id=str(response.get("client_order_id") or (response.get("order") or {}).get("client_order_id") or request.client_order_id()),
            exit_reason=reason,
            notes=f"live_auto_exit_submitted cycle={cycle}",
        )
        record_signal_event(
            stage="live_exit_submitted",
            ticker=ticker,
            signal_id=str(trade.get("signal_id") or ""),
            signal_context={"source": "live_auto", "cycle": cycle, "exit_reason": reason},
            order_request=request.model_dump(),
            order_payload=preview["payload"],
            submit_response=response,
            notes=f"live_auto_exit_submitted:{reason}",
        )
        print(f"[live-auto] cycle={cycle} exit_submitted ticker={ticker} reason={reason}")
    return decisions


def run_live_cycle(*, cycle: int) -> dict[str, Any]:
    executor = DemoOrderExecutor()
    manager = LiveTradeManager()
    observe_memory = ObserveLiquidityMemory()
    try:
        print()
        print(f"[live-auto] {'=' * 24}")
        print(f"[live-auto] cycle={cycle} start")
        executor.sync()
        manager.sync_with_ledgers(order_ledger=executor.ledger, position_ledger=executor.positions)
        if (
            settings.live_max_consecutive_losses > 0
            and manager.state.consecutive_loss_count >= settings.live_max_consecutive_losses
        ):
            LiveRiskManager().enable_kill_switch(
                reason=f"consecutive_losses:{manager.state.consecutive_loss_count}"
            )
        trade_summary = manager.summary()
        print(
            f"[live-auto] cycle={cycle} trade_state "
            f"active={int(trade_summary.get('active_trades', 0) or 0)} "
            f"open={int(trade_summary.get('open_trades', 0) or 0)} "
            f"pending_entry={int(trade_summary.get('pending_entry_trades', 0) or 0)} "
            f"pending_exit={int(trade_summary.get('pending_exit_trades', 0) or 0)} "
            f"cooldowns={len(trade_summary.get('cooldowns') or {})} "
            f"family_cooldowns={len(trade_summary.get('family_cooldowns') or {})} "
            f"loss_streak={int(trade_summary.get('consecutive_loss_count', 0) or 0)}"
        )
        exit_decisions = manage_live_exits(cycle=cycle, executor=executor, manager=manager)
        if exit_decisions:
            close_count = sum(1 for decision in exit_decisions if str(decision.get("action") or "") == "close")
            hold_count = sum(1 for decision in exit_decisions if str(decision.get("action") or "") != "close")
            print(f"[live-auto] cycle={cycle} exits close={close_count} hold={hold_count}")
            for decision in exit_decisions[:3]:
                print(
                    f"[live-auto] cycle={cycle} exit_check={decision.get('ticker')} "
                    f"side={str(decision.get('side') or '').upper()} "
                    f"action={decision.get('action')} reason={decision.get('reason')} "
                    f"entry={_safe_float(decision.get('entry_price')):.3f} "
                    f"mark={_safe_float(decision.get('mark_price')):.3f}"
                )
        if any(decision.get("action") == "close" for decision in exit_decisions):
            executor.sync()
            manager.sync_with_ledgers(order_ledger=executor.ledger, position_ledger=executor.positions)

        active_trade_count = len(manager.active_trades())
        if active_trade_count >= settings.live_max_open_positions:
            print(
                f"[live-auto] cycle={cycle} entry_blocked=local_active_trade_cap "
                f"active={active_trade_count} cap={settings.live_max_open_positions}"
            )
            return {
                "submitted": False,
                "reason": "local_active_trade_cap",
                "exit_decisions": exit_decisions,
                "live_trade_summary": manager.summary(),
                "selection_diagnostics": {},
            }

        selection = select_live_candidate(manager) or {}
        candidate_row = selection.get("selected")
        diagnostics = selection.get("diagnostics") or {}
        print(
            f"[live-auto] cycle={cycle} queue={int(diagnostics.get('queue_rows', 0) or 0)} "
            f"eligible={int(diagnostics.get('eligible_candidates', 0) or 0)} "
            f"blocked_recent={int(diagnostics.get('blocked_recent_or_active', 0) or 0)} "
            f"promo_blocked={int(diagnostics.get('promotion_blocked', 0) or 0)} "
            f"risk_blocked={int(diagnostics.get('risk_blocked', 0) or 0)} "
            f"profit_blocked={int(diagnostics.get('profit_blocked', 0) or 0)} "
            f"family_blocked={int(diagnostics.get('family_cooldown_blocked', 0) or 0)} "
            f"book_fetch_failed={int(diagnostics.get('book_fetch_failed', 0) or 0)}"
        )
        for example in list(diagnostics.get("queue_examples") or [])[:3]:
            print(
                f"[live-auto] cycle={cycle} queue_candidate={example.get('ticker')} "
                f"side={str(example.get('side') or '').upper()} "
                f"edge={_safe_float(example.get('edge_bps')):+.0f}bps "
                f"conf={_safe_float(example.get('confidence')):.2f} "
                f"score={_safe_float(example.get('queue_score')):.1f} "
                f"source={example.get('source')}"
            )
        top_blockers = diagnostics.get("top_blockers") or {}
        if top_blockers:
            blocker_summary = ",".join(f"{name}:{count}" for name, count in top_blockers.items())
            print(f"[live-auto] cycle={cycle} blockers={blocker_summary}")
        for example in list(diagnostics.get("blocked_examples") or [])[:3]:
            print(
                f"[live-auto] cycle={cycle} rejected={example.get('ticker')} "
                f"side={str(example.get('side') or '').upper()} "
                f"edge={_safe_float(example.get('edge_bps')):+.0f}bps "
                f"conf={_safe_float(example.get('confidence')):.2f} "
                f"why={','.join(example.get('blockers') or [])}"
            )

        if candidate_row is None:
            observe_context = _recent_observe_context(minutes=settings.live_assist_queue_window_minutes)
            if diagnostics.get("queue_rows", 0) == 0:
                print(
                    f"[live-auto] cycle={cycle} queue_empty window={settings.live_assist_queue_window_minutes}m "
                    f"source={settings.observe_delta_log_file.name},{settings.observe_alert_log_file.name}"
                )
                if observe_context.get("observe_seen"):
                    print(
                        f"[live-auto] cycle={cycle} observe_context "
                        f"latest_cycle={int(observe_context.get('latest_cycle') or 0)} "
                        f"candidates={int(observe_context.get('candidate_count') or 0)} "
                        f"tradeable={int(observe_context.get('tradeable_count') or 0)} "
                        f"fresh={'yes' if observe_context.get('within_window') else 'no'}"
                    )
                    themes = observe_context.get("themes") or {}
                    if themes:
                        theme_summary = ",".join(
                            f"{name}:{count}"
                            for name, count in sorted(themes.items(), key=lambda item: (-int(item[1]), item[0]))[:4]
                        )
                        print(f"[live-auto] cycle={cycle} observe_themes={theme_summary}")
                    for row in list(observe_context.get("near_misses") or [])[:3]:
                        print(
                            f"[live-auto] cycle={cycle} observe_miss={row.get('ticker')} "
                            f"reason={row.get('reason')} ref={_safe_float(row.get('reference_price')):.3f} "
                            f"ask={_safe_float(row.get('yes_ask')):.3f} "
                            f"spread={_safe_float(row.get('spread')):.3f} "
                            f"vol={_safe_float(row.get('volume')):.0f}"
                        )
                else:
                    print(
                        f"[live-auto] cycle={cycle} observe_context unavailable "
                        f"run observe first or widen LIVE_ASSIST_QUEUE_WINDOW_MINUTES"
                    )
            print(f"[live-auto] cycle={cycle} no eligible live-capable candidate")
            return {
                "submitted": False,
                "reason": "no_eligible_candidate",
                "exit_decisions": exit_decisions,
                "live_trade_summary": manager.summary(),
                "selection_diagnostics": diagnostics,
                "observe_context": observe_context if diagnostics.get("queue_rows", 0) == 0 else {},
            }

        ticker = str(candidate_row.get("ticker") or "")
        candidate = candidate_row.get("candidate") or {}
        side = str(candidate_row.get("side") or "yes").lower()
        market = candidate_row.get("market") or {}
        tradeability = candidate_row.get("tradeability") or {}
        profitability = candidate_row.get("profitability") or {}
        risk_report = candidate_row.get("risk_report") or {}
        recent_signal = find_recent_signal_for_ticker(ticker)
        signal_id = str(
            (recent_signal or {}).get("signal_id")
            or build_signal_id(ticker, side, candidate.get("entry_price"), settings.live_order_max_cost_cents, cycle)
        )
        request = OrderPreviewRequest(
            ticker=ticker,
            side=side,
            action="buy",
            count=1,
            yes_price=_suggest_price_cents(candidate, tradeability, market),
            max_cost=settings.live_order_max_cost_cents,
            time_in_force="immediate_or_cancel",
            idempotency_key=f"live-auto-{cycle}-{ticker}-{int(time.time())}",
            signal_id=signal_id,
        )
        event_key = observe_memory.event_key_for_ticker(ticker)
        preview = executor.preview(request)
        record_signal_event(
            stage="live_order_preview",
            ticker=ticker,
            signal_id=signal_id,
            candidate=candidate,
            signal_context={
                "queue_score": candidate_row.get("queue_score"),
                "promotion": candidate_row.get("promotion"),
                "tradeability": tradeability,
                "profitability": profitability,
                "cycle": cycle,
                "source": "live_auto",
            },
            market_summary={
                "ticker": preview["market"].get("ticker"),
                "title": preview["market"].get("title"),
                "status": preview["market"].get("status"),
                "yes_bid_dollars": preview["market"].get("yes_bid_dollars") or preview["market"].get("yes_bid"),
                "yes_ask_dollars": preview["market"].get("yes_ask_dollars") or preview["market"].get("yes_ask"),
                "last_price_dollars": preview["market"].get("last_price_dollars") or preview["market"].get("last_price"),
            },
            orderbook_summary=preview["orderbook"],
            risk_summary=risk_report,
            order_request=request.model_dump(),
            order_payload=preview["payload"],
            notes="live_auto_preview_generated",
        )
        print(
            f"[live-auto] cycle={cycle} selected={ticker} side={side.upper()} "
            f"edge={_safe_float(candidate.get('edge_bps')):+.0f}bps "
            f"conf={_safe_float(candidate.get('confidence')):.2f} "
            f"price={request.yes_price}c "
            f"net_edge={_safe_float(profitability.get('net_edge_cents')):.2f}c "
            f"rr={_safe_float(profitability.get('reward_risk')):.2f}"
        )

        if not settings.live_autonomous_submit_enabled or not settings.live_order_submit_enabled:
            print("[live-auto] preview only; submit gate is disabled")
            return {
                "submitted": False,
                "reason": "submit_gate_disabled",
                "ticker": ticker,
                "exit_decisions": exit_decisions,
                "live_trade_summary": manager.summary(),
                "selection_diagnostics": diagnostics,
            }

        response = executor.submit(request)
        entry_price = request.yes_price / 100.0
        manager.record_entry_submission(
            ticker=ticker,
            side=side,
            signal_id=signal_id,
            contracts=request.count,
            entry_price=entry_price,
            entry_order_id=str(response.get("order_id") or (response.get("order") or {}).get("order_id") or ""),
            entry_client_order_id=str(response.get("client_order_id") or (response.get("order") or {}).get("client_order_id") or request.client_order_id()),
            target_price=_entry_target_price(candidate, entry_price),
            stop_price=_entry_stop_price(candidate, entry_price),
            max_hold_minutes=settings.live_max_hold_minutes,
            notes=f"live_auto_entry_submitted cycle={cycle}",
        )
        sync = executor.sync()
        manager.sync_with_ledgers(order_ledger=executor.ledger, position_ledger=executor.positions)
        record_signal_event(
            stage="live_order_submitted",
            ticker=ticker,
            signal_id=signal_id,
            candidate=candidate,
            signal_context={
                "queue_score": candidate_row.get("queue_score"),
                "promotion": candidate_row.get("promotion"),
                "tradeability": tradeability,
                "profitability": profitability,
                "cycle": cycle,
                "source": "live_auto",
            },
            market_summary={
                "ticker": preview["market"].get("ticker"),
                "title": preview["market"].get("title"),
                "status": preview["market"].get("status"),
                "yes_bid_dollars": preview["market"].get("yes_bid_dollars") or preview["market"].get("yes_bid"),
                "yes_ask_dollars": preview["market"].get("yes_ask_dollars") or preview["market"].get("yes_ask"),
                "last_price_dollars": preview["market"].get("last_price_dollars") or preview["market"].get("last_price"),
            },
            orderbook_summary=preview["orderbook"],
            risk_summary=risk_report,
            order_request=request.model_dump(),
            order_payload=preview["payload"],
            submit_response=response,
            sync_summary=sync,
            notes="live_auto_submitted_and_synced",
        )
        observe_memory.record_outcome(
            market_ticker=ticker,
            event_key=event_key,
            stage="live_order_submitted",
            side=side,
        )
        print(f"[live-auto] cycle={cycle} submitted ticker={ticker} order_id={response.get('order_id') or (response.get('order') or {}).get('order_id') or ''}")
        return {
            "submitted": True,
            "ticker": ticker,
            "response": response,
            "sync": sync,
            "exit_decisions": exit_decisions,
            "live_trade_summary": manager.summary(),
            "selection_diagnostics": diagnostics,
        }
    finally:
        executor.close()


def run_live_loop(*, max_cycles: int | None = None, poll_seconds: float | None = None) -> None:
    if settings.kalshi_env != "prod":
        raise SystemExit("Autonomous live mode requires KALSHI_ENV=prod")
    if not settings.live_autonomous_enabled:
        raise SystemExit("Autonomous live mode is disabled. Set LIVE_AUTONOMOUS_ENABLED=true to proceed.")

    client = KalshiRestClient()
    try:
        if not client.is_authenticated():
            raise SystemExit("Autonomous live mode requires configured Kalshi API credentials")
    finally:
        client.close()

    max_cycles = settings.live_autonomous_max_cycles if max_cycles is None else max_cycles
    poll_seconds = settings.live_autonomous_poll_seconds if poll_seconds is None else poll_seconds

    print(
        "[live-auto] starting"
        f" env={settings.kalshi_env}"
        f" submit={'yes' if settings.live_autonomous_submit_enabled and settings.live_order_submit_enabled else 'no'}"
        f" max_cost_cents={settings.live_order_max_cost_cents}"
        f" poll_seconds={float(poll_seconds):.0f}"
        f" queue_top={settings.live_autonomous_queue_top}"
        f" min_edge_bps={settings.live_assist_min_edge_bps:.0f}"
    )
    try:
        readiness = _startup_readiness_snapshot()
    except httpx.HTTPError as exc:
        print(f"[live-auto] readiness error={exc}")
    else:
        if not readiness.get("ok"):
            print(
                f"[live-auto] readiness ready=no error={readiness.get('error') or 'unknown'}"
            )
        else:
            print(
                f"[live-auto] readiness ready={'yes' if readiness.get('ready_for_live_trading') else 'no'} "
                f"risk={'yes' if readiness.get('risk_ok') else 'no'} "
                f"kill_switch={'yes' if readiness.get('kill_switch_enabled') else 'no'} "
                f"orders_last_hour={int(readiness.get('orders_last_hour') or 0)} "
                f"reconcile_mismatches={int(readiness.get('reconcile_mismatch_count') or 0)} "
                f"open_positions={int(readiness.get('open_positions') or 0)} "
                f"open_orders={int(readiness.get('open_orders') or 0)} "
                f"balance=${_safe_float(readiness.get('balance_dollars')):.2f} "
                f"daily_loss=${_safe_float(readiness.get('daily_loss_dollars')):.2f}"
            )
            blockers = list(readiness.get("blockers") or [])
            if blockers:
                print(f"[live-auto] readiness blockers={','.join(blockers)}")
            if readiness.get("kill_switch_enabled"):
                print(
                    f"[live-auto] readiness kill_switch_reason="
                    f"{readiness.get('kill_switch_reason') or 'none'}"
                )

    cycle = 0
    while True:
        cycle += 1
        try:
            run_live_cycle(cycle=cycle)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code if exc.response is not None else "unknown"
            print(f"[live-auto] cycle={cycle} http_status={status} error={exc}")
        except httpx.HTTPError as exc:
            print(f"[live-auto] cycle={cycle} transport_error={exc}")

        if max_cycles > 0 and cycle >= max_cycles:
            break
        time.sleep(max(1.0, float(poll_seconds)))
