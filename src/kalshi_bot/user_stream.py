from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Iterable

from kalshi_bot.clients.websocket import KalshiWebSocketClient
from kalshi_bot.config import settings
from kalshi_bot.execution_analytics import (
    elapsed_seconds,
    extract_fill_price_dollars,
    fill_quality_score,
    safe_float,
    slippage_bps,
)
from kalshi_bot.logger import log
from kalshi_bot.observe_memory import ObserveLiquidityMemory
from kalshi_bot.order_ledger import LocalOrderLedger
from kalshi_bot.position_ledger import LocalPositionLedger
from kalshi_bot.signal_journal import record_signal_event
from kalshi_bot.utils.persistence import append_jsonl


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class UserStreamMonitor:
    def __init__(self) -> None:
        self.ws_client = KalshiWebSocketClient()
        self.order_ledger = LocalOrderLedger()
        self.position_ledger = LocalPositionLedger()
        self.observe_memory = ObserveLiquidityMemory()

    async def run(
        self,
        *,
        market_tickers: Iterable[str] | None = None,
        include_fills: bool = True,
    ) -> None:
        async for message in self.ws_client.stream_user_activity(
            market_tickers=market_tickers,
            include_fills=include_fills,
        ):
            self._handle_message(message)

    def consume(
        self,
        *,
        market_tickers: Iterable[str] | None = None,
        include_fills: bool = True,
    ) -> None:
        asyncio.run(self.run(market_tickers=market_tickers, include_fills=include_fills))

    def _handle_message(self, message: dict) -> None:
        event_type = str(message.get("type") or "")
        payload = message.get("msg") or {}

        tracked_order = None
        tracked_position = None
        if event_type == "user_order":
            tracked_order = self.order_ledger.update_from_ws_message(payload)
        elif event_type == "market_position":
            tracked_position = self.position_ledger.update_from_ws_message(
                payload,
                self.order_ledger.list_orders(),
            )
        elif event_type == "fill":
            tracked_order = self.order_ledger.find(
                order_id=str(payload.get("order_id") or ""),
                client_order_id=str(payload.get("client_order_id") or ""),
            )
            self._record_fill_signal(payload, tracked_order)

        append_jsonl(
            str(settings.user_stream_log_file),
            {
                "recorded_at": utc_now_iso(),
                "type": event_type,
                "message": message,
                "tracked_order_id": getattr(tracked_order, "order_id", ""),
                "tracked_position_ticker": getattr(tracked_position, "ticker", ""),
            },
        )
        self._print_summary(event_type, payload)

    def _print_summary(self, event_type: str, payload: dict) -> None:
        if event_type == "user_order":
            print(
                f"[ws] user_order ticker={payload.get('ticker','')} "
                f"status={payload.get('status','')} side={payload.get('side','')} "
                f"remaining={payload.get('remaining_count_fp','')}"
            )
            log.info(
                "WS user_order ticker=%s status=%s side=%s remaining=%s",
                payload.get("ticker", ""),
                payload.get("status", ""),
                payload.get("side", ""),
                payload.get("remaining_count_fp", ""),
            )
        elif event_type == "market_position":
            print(
                f"[ws] market_position ticker={payload.get('market_ticker','')} "
                f"position={payload.get('position_fp','')} "
                f"pnl={payload.get('realized_pnl_dollars','')}"
            )
            log.info(
                "WS market_position ticker=%s position=%s pnl=%s",
                payload.get("market_ticker", ""),
                payload.get("position_fp", ""),
                payload.get("realized_pnl_dollars", ""),
            )
        elif event_type == "fill":
            print(
                f"[ws] fill ticker={payload.get('market_ticker','')} "
                f"action={payload.get('action','')} side={payload.get('side','')} "
                f"count={payload.get('count_fp','')} "
                f"price={payload.get('price_dollars', payload.get('price', ''))}"
            )
            log.info(
                "WS fill ticker=%s action=%s side=%s count=%s price=%s",
                payload.get("market_ticker", ""),
                payload.get("action", ""),
                payload.get("side", ""),
                payload.get("count_fp", ""),
                payload.get("price_dollars", payload.get("price", "")),
            )
        else:
            print(f"[ws] type={event_type}")
            log.info("WS type=%s", event_type)

    def _record_fill_signal(self, payload: dict, tracked_order) -> None:
        if tracked_order is None or not getattr(tracked_order, "signal_id", ""):
            return
        ticker = str(payload.get("market_ticker") or payload.get("ticker") or tracked_order.ticker or "")
        fill_count = safe_float(payload.get("count_fp") or payload.get("count") or 0.0)
        fill_price_dollars = extract_fill_price_dollars(payload, fallback_price_cents=int(getattr(tracked_order, "yes_price", 0) or 0))
        intended_price_dollars = extract_fill_price_dollars({}, fallback_price_cents=int(getattr(tracked_order, "yes_price", 0) or 0))
        slippage = slippage_bps(
            intended_price_dollars=intended_price_dollars,
            fill_price_dollars=fill_price_dollars,
            action=str(getattr(tracked_order, "action", "") or payload.get("action") or "buy"),
        )
        filled_at = utc_now_iso()
        time_to_fill_seconds = elapsed_seconds(str(getattr(tracked_order, "created_at", "") or ""), filled_at)
        quality = fill_quality_score(slippage_bps_value=slippage, fill_count=fill_count)
        record_signal_event(
            stage="fill_execution",
            ticker=ticker,
            signal_id=str(getattr(tracked_order, "signal_id", "") or ""),
            order_request={
                "order_id": getattr(tracked_order, "order_id", ""),
                "client_order_id": getattr(tracked_order, "client_order_id", ""),
                "side": getattr(tracked_order, "side", ""),
                "action": getattr(tracked_order, "action", ""),
                "intended_price_dollars": round(intended_price_dollars, 4),
            },
            submit_response=payload,
            sync_summary={
                "fill_price_dollars": round(fill_price_dollars, 4),
                "fill_count": fill_count,
                "slippage_bps": round(slippage, 2),
                "time_to_fill_seconds": round(time_to_fill_seconds, 2),
                "fill_quality_score": round(quality, 4),
            },
            notes="user_stream_fill_execution",
        )
        self.observe_memory.record_outcome_value(
            market_ticker=ticker,
            event_key=self.observe_memory.event_key_for_ticker(ticker),
            stage="fill_execution_quality",
            outcome_value=quality,
            side=str(getattr(tracked_order, "side", "") or payload.get("side") or ""),
        )
