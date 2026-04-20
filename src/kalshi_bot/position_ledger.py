from __future__ import annotations

from datetime import datetime, timezone

from kalshi_bot.config import settings
from kalshi_bot.models import DemoPosition, PositionLedger, TrackedOrder
from kalshi_bot.utils.persistence import atomic_write_json, load_json_file


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class LocalPositionLedger:
    def __init__(self) -> None:
        self.path = str(settings.position_ledger_file)
        self.ledger = self._load()

    def _load(self) -> PositionLedger:
        payload = load_json_file(self.path, default=None)
        if payload:
            return PositionLedger.model_validate(payload)
        ledger = PositionLedger(updated_at=utc_now_iso())
        atomic_write_json(self.path, ledger.model_dump())
        return ledger

    def list_positions(self) -> list[DemoPosition]:
        return self.ledger.positions

    def refresh_from_api(self, positions_response: dict, tracked_orders: list[TrackedOrder]) -> PositionLedger:
        market_positions = positions_response.get("market_positions") or []
        rebuilt: list[DemoPosition] = []
        for row in market_positions:
            ticker = str(row.get("ticker") or "")
            related = [order for order in tracked_orders if order.ticker == ticker]
            related_signal_sides = {
                order.signal_id: order.side
                for order in related
                if order.signal_id and order.side
            }
            rebuilt.append(
                DemoPosition(
                    ticker=ticker,
                    position_fp=str(row.get("position_fp") or "0.00"),
                    total_traded_dollars=str(row.get("total_traded_dollars") or "0.0000"),
                    market_exposure_dollars=str(row.get("market_exposure_dollars") or "0.0000"),
                    realized_pnl_dollars=str(row.get("realized_pnl_dollars") or "0.0000"),
                    fees_paid_dollars=str(row.get("fees_paid_dollars") or "0.0000"),
                    last_updated_ts=str(row.get("last_updated_ts") or ""),
                    related_order_ids=[order.order_id for order in related if order.order_id],
                    related_client_order_ids=[order.client_order_id for order in related if order.client_order_id],
                    related_signal_ids=[order.signal_id for order in related if order.signal_id],
                    related_signal_sides=related_signal_sides,
                )
            )
        self.ledger = PositionLedger(positions=rebuilt, source="portfolio_positions", updated_at=utc_now_iso())
        self._save()
        return self.ledger

    def update_from_ws_message(self, message: dict, tracked_orders: list[TrackedOrder]) -> DemoPosition | None:
        ticker = str(message.get("market_ticker") or message.get("ticker") or "")
        if not ticker:
            return None
        related = [order for order in tracked_orders if order.ticker == ticker]
        related_signal_sides = {
            order.signal_id: order.side
            for order in related
            if order.signal_id and order.side
        }
        updated = DemoPosition(
            ticker=ticker,
            position_fp=str(message.get("position_fp") or "0.00"),
            total_traded_dollars=str(message.get("total_traded_dollars") or "0.0000"),
            market_exposure_dollars=str(
                message.get("market_exposure_dollars")
                or message.get("position_cost_dollars")
                or "0.0000"
            ),
            realized_pnl_dollars=str(message.get("realized_pnl_dollars") or "0.0000"),
            fees_paid_dollars=str(message.get("fees_paid_dollars") or "0.0000"),
            last_updated_ts=str(message.get("last_updated_ts") or utc_now_iso()),
            related_order_ids=[order.order_id for order in related if order.order_id],
            related_client_order_ids=[order.client_order_id for order in related if order.client_order_id],
            related_signal_ids=[order.signal_id for order in related if order.signal_id],
            related_signal_sides=related_signal_sides,
        )
        self._upsert(updated)
        return updated

    def _save(self) -> None:
        atomic_write_json(self.path, self.ledger.model_dump())

    def _upsert(self, updated: DemoPosition) -> None:
        replaced = False
        positions: list[DemoPosition] = []
        for position in self.ledger.positions:
            if position.ticker == updated.ticker:
                positions.append(updated)
                replaced = True
            else:
                positions.append(position)
        if not replaced:
            positions.append(updated)
        self.ledger = PositionLedger(positions=positions, source="websocket_or_api", updated_at=utc_now_iso())
        self._save()
