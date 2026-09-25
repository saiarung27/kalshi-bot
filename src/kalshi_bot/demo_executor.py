from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from kalshi_bot.clients.rest import KalshiRestClient
from kalshi_bot.config import settings
from kalshi_bot.execution_analytics import elapsed_seconds, realized_return_ratio
from kalshi_bot.models import OrderPreviewRequest
from kalshi_bot.observe_memory import ObserveLiquidityMemory
from kalshi_bot.order_ledger import LocalOrderLedger
from kalshi_bot.position_ledger import LocalPositionLedger
from kalshi_bot.signal_journal import record_signal_event
from kalshi_bot.utils.persistence import append_jsonl


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class DemoOrderExecutor:
    def __init__(self) -> None:
        self.client = KalshiRestClient()
        self.ledger = LocalOrderLedger()
        self.positions = LocalPositionLedger()
        self.observe_memory = ObserveLiquidityMemory()

    def close(self) -> None:
        self.client.close()

    def preview(self, request: OrderPreviewRequest) -> dict[str, Any]:
        market = self.client.get_market(request.ticker)
        book = self.client.get_market_orderbook(request.ticker)
        payload = request.to_order_payload()
        if request.signal_id:
            record_signal_event(
                stage="executor_preview",
                ticker=request.ticker,
                signal_id=request.signal_id,
                market_summary={
                    "ticker": market.get("ticker"),
                    "title": market.get("title"),
                    "status": market.get("status"),
                    "yes_bid_dollars": market.get("yes_bid_dollars") or market.get("yes_bid"),
                    "yes_ask_dollars": market.get("yes_ask_dollars") or market.get("yes_ask"),
                    "last_price_dollars": market.get("last_price_dollars") or market.get("last_price"),
                },
                orderbook_summary=book,
                order_request=request.model_dump(),
                order_payload=payload,
                notes="executor_preview_snapshot",
            )
        return {"market": market, "orderbook": book, "payload": payload}

    def submit(self, request: OrderPreviewRequest) -> dict[str, Any]:
        payload = request.to_order_payload()
        response = self.client.create_order(payload)
        tracked = self.ledger.record_created(request, response)
        self._record("create_order", request=request.model_dump(), payload=payload, response=response)
        if request.signal_id:
            record_signal_event(
                stage="executor_submit",
                ticker=request.ticker,
                signal_id=request.signal_id,
                order_request=request.model_dump(),
                order_payload=payload,
                submit_response=response,
                notes=f"order_created client_order_id={tracked.client_order_id}",
            )
        return response

    def fetch_order(self, order_id: str) -> dict[str, Any]:
        response = self.client.get_order(order_id)
        self.ledger.update_from_response(response)
        self._record("get_order", request={"order_id": order_id}, response=response)
        return response

    def fetch_orders(self, *, limit: int = 25, status: str | None = None) -> dict[str, Any]:
        response = self.client.get_orders(limit=limit, status=status)
        self._record("get_orders", request={"limit": limit, "status": status or ""}, response=response)
        return response

    def cancel(self, order_id: str) -> dict[str, Any]:
        response = self.client.cancel_order(order_id)
        self.ledger.update_from_response(response)
        self._record("cancel_order", request={"order_id": order_id}, response=response)
        return response

    def amend(
        self,
        order_id: str,
        request: OrderPreviewRequest,
        *,
        price_cents: int | None = None,
        count: int | None = None,
    ) -> dict[str, Any]:
        payload = request.to_amend_payload(price_cents=price_cents, count=count)
        response = self.client.amend_order(order_id, payload)
        self.ledger.update_from_response(response)
        self._record(
            "amend_order",
            request={"order_id": order_id, **request.model_dump()},
            payload=payload,
            response=response,
        )
        return response

    def decrease(
        self, order_id: str, *, reduce_by=None, reduce_to=None
    ) -> dict[str, Any]:
        response = self.client.decrease_order(
            order_id, reduce_by=reduce_by, reduce_to=reduce_to
        )
        self.ledger.update_from_response(response)
        self._record(
            "decrease_order",
            request={
                "order_id": order_id,
                "reduce_by": reduce_by,
                "reduce_to": reduce_to,
            },
            response=response,
        )
        return response

    def reconcile_orders(self) -> list[dict[str, Any]]:
        transitions: list[dict[str, Any]] = []
        for tracked in self.ledger.list_orders():
            if not tracked.order_id:
                continue
            before_status = tracked.status
            response = self.client.get_order(tracked.order_id)
            updated = self.ledger.update_from_response(response)
            after_status = updated.status if updated else before_status
            transitions.append(
                {
                    "order_id": tracked.order_id,
                    "client_order_id": tracked.client_order_id,
                    "ticker": tracked.ticker,
                    "before_status": before_status,
                    "after_status": after_status,
                    "changed": before_status != after_status,
                }
            )
        position_summary = self.refresh_positions()
        self._record(
            "reconcile_orders",
            request={"tracked_orders": len(self.ledger.list_orders())},
            response={"transitions": transitions, "positions": position_summary},
        )
        self._record_signal_transitions(transitions)
        return transitions

    def refresh_positions(self) -> dict[str, Any]:
        response = self.client.get_positions()
        ledger = self.positions.refresh_from_api(response, self.ledger.list_orders())
        summary = {
            "position_count": len(ledger.positions),
            "tickers": [position.ticker for position in ledger.positions],
        }
        self._record("refresh_positions", request={}, response={"summary": summary, "raw": response})
        self._record_position_signals(ledger.positions, summary)
        return summary

    def sync(self) -> dict[str, Any]:
        transitions = self.reconcile_orders()
        position_ledger = self.positions.ledger
        orders = self.ledger.list_orders()

        summary = {
            "tracked_orders": len(orders),
            "changed_orders": sum(1 for row in transitions if row.get("changed")),
            "open_positions": len(position_ledger.positions),
            "tickers": [position.ticker for position in position_ledger.positions],
            "total_exposure_dollars": round(
                sum(_safe_float(position.market_exposure_dollars) for position in position_ledger.positions), 4
            ),
            "total_realized_pnl_dollars": round(
                sum(_safe_float(position.realized_pnl_dollars) for position in position_ledger.positions), 4
            ),
            "total_fees_paid_dollars": round(
                sum(_safe_float(position.fees_paid_dollars) for position in position_ledger.positions), 4
            ),
            "order_status_counts": _status_counts(orders),
        }
        payload = {"summary": summary, "transitions": transitions}
        self._record("sync", request={}, response=payload)
        return payload

    def _record(
        self,
        action: str,
        *,
        request: dict[str, Any],
        response: dict[str, Any],
        payload: dict[str, Any] | None = None,
    ) -> None:
        append_jsonl(
            str(settings.order_log_file),
            {
                "recorded_at": utc_now_iso(),
                "action": action,
                "request": request,
                "payload": payload or {},
                "response": response,
            },
        )

    def _record_signal_transitions(self, transitions: list[dict[str, Any]]) -> None:
        for transition in transitions:
            tracked = self.ledger.find(
                order_id=str(transition.get("order_id") or ""),
                client_order_id=str(transition.get("client_order_id") or ""),
            )
            if tracked is None or not tracked.signal_id:
                continue
            record_signal_event(
                stage="order_reconcile",
                ticker=tracked.ticker,
                signal_id=tracked.signal_id,
                order_request={
                    "client_order_id": tracked.client_order_id,
                    "order_id": tracked.order_id,
                    "ticker": tracked.ticker,
                    "count": tracked.count,
                    "yes_price": tracked.yes_price,
                },
                submit_response=tracked.last_response,
                sync_summary=transition,
                notes="order_status_reconciled",
            )
            after_status = str(transition.get("after_status") or "").lower()
            if after_status in {"filled", "executed", "partially_filled", "partial_fill"}:
                self.observe_memory.record_outcome_value(
                    market_ticker=tracked.ticker,
                    event_key=self.observe_memory.event_key_for_ticker(tracked.ticker),
                    stage="order_reconciled_filled",
                    outcome_value=0.75 if "partial" in after_status else 1.0,
                    side=tracked.side,
                )

    def _record_position_signals(self, positions: list[Any], summary: dict[str, Any]) -> None:
        for position in positions:
            signal_ids = list(getattr(position, "related_signal_ids", []) or [])
            signal_sides = dict(getattr(position, "related_signal_sides", {}) or {})
            realized_pnl = _safe_float(getattr(position, "realized_pnl_dollars", 0.0))
            exposure = _safe_float(getattr(position, "market_exposure_dollars", 0.0))
            for signal_id in signal_ids:
                related_orders = [
                    order
                    for order in self.ledger.list_orders()
                    if order.signal_id == signal_id and order.ticker == position.ticker
                ]
                started_at = min(
                    (str(order.created_at or "") for order in related_orders if getattr(order, "created_at", "")),
                    default="",
                )
                return_ratio = realized_return_ratio(
                    realized_pnl_dollars=realized_pnl,
                    exposure_dollars=exposure,
                )
                time_to_exit_seconds = elapsed_seconds(started_at, utc_now_iso()) if started_at else 0.0
                record_signal_event(
                    stage="position_refresh",
                    ticker=position.ticker,
                    signal_id=signal_id,
                    sync_summary={
                        "position_fp": getattr(position, "position_fp", ""),
                        "market_exposure_dollars": getattr(position, "market_exposure_dollars", ""),
                        "realized_pnl_dollars": getattr(position, "realized_pnl_dollars", ""),
                        "fees_paid_dollars": getattr(position, "fees_paid_dollars", ""),
                        "realized_return_ratio": round(return_ratio, 4),
                        "time_to_exit_seconds": round(time_to_exit_seconds, 2),
                        "summary": summary,
                    },
                    notes="position_state_refreshed",
                )
                side = str(signal_sides.get(signal_id) or "")
                if realized_pnl > 0:
                    normalized = min(1.0, realized_pnl / max(exposure, 1.0)) if exposure > 0 else 1.0
                    self.observe_memory.record_outcome_value(
                        market_ticker=position.ticker,
                        event_key=self.observe_memory.event_key_for_ticker(position.ticker),
                        stage="position_realized_profit",
                        outcome_value=max(0.25, normalized),
                        side=side,
                    )
                elif realized_pnl < 0:
                    normalized = min(1.0, abs(realized_pnl) / max(exposure, 1.0)) if exposure > 0 else 1.0
                    self.observe_memory.record_outcome_value(
                        market_ticker=position.ticker,
                        event_key=self.observe_memory.event_key_for_ticker(position.ticker),
                        stage="position_realized_loss",
                        outcome_value=-max(0.25, normalized),
                        side=side,
                    )


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _status_counts(orders: list[Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for order in orders:
        status = str(getattr(order, "status", "") or "unknown")
        counts[status] = counts.get(status, 0) + 1
    return counts
