#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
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
from kalshi_bot.live_trade_manager import LiveTradeManager
from kalshi_bot.live_assist import load_assisted_queue, promotion_status
from kalshi_bot.orderbook import summarize_orderbook
from assist_live_queue import enrich_queue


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
        "reconcile_reasons": list(checks.get("reconcile", {}).get("mismatch_reasons") or []),
        "kill_switch_enabled": bool(checks.get("kill_switch", {}).get("enabled")),
        "kill_switch_reason": str(checks.get("kill_switch", {}).get("reason") or ""),
    }


def reenable_conditions_lines(risk_gate: dict[str, Any]) -> list[str]:
    blockers = list(risk_gate.get("blockers") or [])
    if not blockers:
        return ["all live-readiness checks are currently green"]

    mapping = {
        "kill_switch": "kill switch must be disabled",
        "min_balance": "minimum balance check must pass",
        "daily_loss_cap": "daily loss must be back under the configured cap",
        "total_exposure": "total exposure must be back under the configured cap",
        "ticker_exposure": "per-ticker exposure must be back under the configured cap",
        "open_positions": "open position count must be at or below the configured cap",
        "planned_order_notional": "planned order notional must fit inside the configured order cap",
        "order_rate": "recent order count over the last hour must be at or below the configured cap",
        "open_orders": "open order count must be at or below the configured cap",
        "reconcile": "local order and position ledgers must match venue state",
        "credentials": "authenticated API credentials must be configured",
    }
    return [mapping.get(blocker, f"{blocker} must return to green") for blocker in blockers]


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
    risk = LiveRiskManager()
    try:
        balance = client.get_balance() if client.is_authenticated() else {}
        positions = client.get_positions() if client.is_authenticated() else {}
        orders = client.get_orders(limit=100) if client.is_authenticated() else {}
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
            risk_report = risk.assess(
                ticker=ticker,
                planned_max_cost_cents=settings.live_order_max_cost_cents,
                balance_payload=balance,
                positions_payload=positions,
                orders_payload=orders,
                auto_halt_on_reconcile_mismatch=False,
            )
            risk_gate = risk_gate_status(risk_report)
            items.append(
                {
                    "ticker": ticker,
                    "candidate": candidate,
                    "promotion": promotion,
                    "risk_gate": risk_gate,
                    "tradeable_now": tradeable_now,
                }
            )
    finally:
        client.close()

    items.sort(
        key=lambda row: (
            not bool((row.get("promotion") or {}).get("live_capable_now") and (row.get("risk_gate") or {}).get("eligible")),
            float((row.get("promotion") or {}).get("distance", 999.0) or 999.0),
            not bool((row.get("risk_gate") or {}).get("eligible")),
            -_safe_float((row.get("candidate") or {}).get("edge_bps")),
        )
    )
    return items[:top]


def live_readiness_snapshot() -> dict[str, Any]:
    client = KalshiRestClient()
    risk = LiveRiskManager()
    checks: dict[str, Any] = {"credentials": {"ok": client.is_authenticated()}}
    try:
        if not client.is_authenticated():
            return {
                "ready": False,
                "checks": checks,
                "risk_gate": {"eligible": False, "blockers": ["credentials"]},
            }
        try:
            balance = client.get_balance()
            checks["balance"] = {"ok": True}
        except (httpx.HTTPError, RuntimeError) as exc:
            balance = {}
            checks["balance"] = {"ok": False, "error": str(exc)}
        try:
            positions = client.get_positions()
            checks["positions"] = {"ok": True}
        except (httpx.HTTPError, RuntimeError) as exc:
            positions = {}
            checks["positions"] = {"ok": False, "error": str(exc)}
        try:
            orders = client.get_orders(limit=100)
            checks["orders"] = {"ok": True}
        except (httpx.HTTPError, RuntimeError) as exc:
            orders = {}
            checks["orders"] = {"ok": False, "error": str(exc)}
        if all(bool(checks.get(name, {}).get("ok")) for name in ("balance", "positions", "orders")):
            risk_report = risk.assess(
                balance_payload=balance,
                positions_payload=positions,
                orders_payload=orders,
                auto_halt_on_reconcile_mismatch=False,
            )
        else:
            risk_report = {"ok": False, "checks": {}, "summary": {}}
        return {
            "ready": bool(client.is_authenticated() and risk_report.get("ok") and settings.kalshi_env == "prod"),
            "checks": checks,
            "risk": risk_report,
            "risk_gate": risk_gate_status(risk_report),
            "env": settings.kalshi_env,
        }
    finally:
        client.close()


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
    base_queue_rows = load_assisted_queue(max(1, top * 5), minutes=minutes)
    queue_rows = enrich_queue(
        base_queue_rows,
        top=max(1, top),
        max_cost=settings.live_order_max_cost_cents,
        preview_top=0,
        minutes=minutes,
        include_untradeable=False,
        include_readiness_blocked=False,
    )
    watch_rows = recent_promotion_watch(minutes, top)
    promotion_rows = closest_to_live_capable(queue_rows, top=top)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "minutes": minutes,
        "top": top,
        "readiness": live_readiness_snapshot(),
        "live_trades": LiveTradeManager().summary(),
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
    readiness = snapshot.get("readiness") or {}
    live_trades = snapshot.get("live_trades") or {}
    risk = readiness.get("risk") or {}
    risk_summary = risk.get("summary") or {}
    risk_gate = readiness.get("risk_gate") or {}

    print("Operator dashboard")
    print(f"Window: last {minutes}m")
    print()

    print("Live readiness")
    print(
        f"  env={readiness.get('env', settings.kalshi_env)} "
        f"ready={'yes' if readiness.get('ready') else 'no'} "
        f"risk={'yes' if risk.get('ok') else 'no'} "
        f"kill_switch={'yes' if risk_gate.get('kill_switch_enabled') else 'no'}"
    )
    print(
        f"  open_positions={int(risk_summary.get('open_positions') or 0)} "
        f"orders_last_hour={int(risk_summary.get('orders_last_hour') or 0)} "
        f"open_orders={int(risk_summary.get('open_like_orders') or 0)} "
        f"daily_loss=${_safe_float(risk_summary.get('daily_loss_dollars')):.2f} "
        f"reconcile_mismatches={int(risk_summary.get('reconcile_mismatch_count') or 0)}"
    )
    print(
        f"  blockers={','.join(risk_gate.get('blockers') or []) or 'none'} "
        f"reconcile_reasons={','.join(risk_gate.get('reconcile_reasons') or []) or 'none'}"
    )
    if not risk_gate.get("eligible", True):
        print("  re-enable conditions:")
        for line in reenable_conditions_lines(risk_gate):
            print(f"    - {line}")
    print()

    print("Live trade state")
    print(
        f"  active={int(live_trades.get('active_trades') or 0)} "
        f"open={int(live_trades.get('open_trades') or 0)} "
        f"pending_entry={int(live_trades.get('pending_entry_trades') or 0)} "
        f"pending_exit={int(live_trades.get('pending_exit_trades') or 0)} "
        f"cooldowns={len(live_trades.get('cooldowns') or {})}"
    )
    for row in list(live_trades.get("rows") or [])[:top]:
        print(
            f"  {row.get('ticker','')} side={str(row.get('side') or 'yes').upper()} "
            f"status={row.get('status','')} contracts={int(row.get('contracts') or 0)} "
            f"entry={_safe_float(row.get('entry_price')):.3f} "
            f"target={_safe_float(row.get('target_price')):.3f} "
            f"stop={_safe_float(row.get('stop_price')):.3f} "
            f"mark={_safe_float(row.get('last_mark_price')):.3f} "
            f"pnl={_safe_float(row.get('unrealized_return_pct')):+.1f}% "
            f"exit_reason={row.get('exit_reason') or 'none'}"
        )
    if not list(live_trades.get("rows") or []):
        print("  none")
    print()

    print("Top assisted queue")
    if not queue_rows:
        if risk_gate.get("eligible"):
            print("  none")
        else:
            print(
                "  suppressed by live readiness: "
                f"{','.join(risk_gate.get('blockers') or []) or 'unknown_blocker'}"
            )
    else:
        for row in queue_rows[:top]:
            candidate = row.get("candidate") or {}
            row_risk_gate = row.get("risk_gate") or {}
            print(
                f"  {row.get('ticker','')} side={str(candidate.get('trade_side','yes')).upper()} "
                f"edge={_safe_float(candidate.get('edge_bps')):+.0f}bps "
                f"conf={_safe_float(candidate.get('confidence')):.2f} "
                f"xq={_safe_float(candidate.get('execution_quality_score')):.2f} "
                f"score={_safe_float(row.get('queue_score')):+.1f} "
                f"tradeable={'yes' if row.get('tradeable_now') else 'no'} "
                f"ready={'yes' if not row.get('suppressed_by_live_readiness') else 'no'} "
                f"risk={'yes' if row_risk_gate.get('eligible') else 'no'} "
                f"live_capable={'yes' if row.get('live_capable_now') else 'no'}"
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
                f"risk={'yes' if row.get('risk_eligible') else 'no'} "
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
            row_risk_gate = row.get("risk_gate") or {}
            print(
                f"  {row.get('ticker','')} side={str(candidate.get('trade_side','yes')).upper()} "
                f"distance={_safe_float(promotion.get('distance')):.2f} "
                f"blockers={','.join(promotion.get('blockers') or [])} "
                f"tradeable={'yes' if row.get('tradeable_now') else 'no'} "
                f"risk={'yes' if row_risk_gate.get('eligible') else 'no'} "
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
