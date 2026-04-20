from __future__ import annotations

from datetime import datetime, timezone

from kalshi_bot.config import settings
from kalshi_bot.models import OrderLedger, OrderPreviewRequest, TrackedOrder
from kalshi_bot.utils.persistence import atomic_write_json, load_json_file


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class LocalOrderLedger:
    def __init__(self) -> None:
        self.path = str(settings.order_ledger_file)
        self.ledger = self._load()

    def _load(self) -> OrderLedger:
        payload = load_json_file(self.path, default=None)
        if payload:
            return OrderLedger.model_validate(payload)
        ledger = OrderLedger(updated_at=utc_now_iso())
        atomic_write_json(self.path, ledger.model_dump())
        return ledger

    def list_orders(self) -> list[TrackedOrder]:
        return self.ledger.orders

    def record_created(self, request: OrderPreviewRequest, response: dict) -> TrackedOrder:
        tracked = TrackedOrder(
            order_id=_extract_order_id(response),
            client_order_id=request.client_order_id(),
            signal_id=request.signal_id,
            ticker=request.ticker,
            side=request.side,
            action=request.action,
            count=request.count,
            yes_price=request.yes_price,
            status=_extract_status(response),
            last_response=response,
            created_at=utc_now_iso(),
            updated_at=utc_now_iso(),
        )
        self._upsert(tracked)
        return tracked

    def update_from_response(self, response: dict) -> TrackedOrder | None:
        order_id = _extract_order_id(response)
        client_order_id = _extract_client_order_id(response)
        if not order_id and not client_order_id:
            return None

        existing = self.find(order_id=order_id, client_order_id=client_order_id)
        if existing is None:
            existing = TrackedOrder(
                order_id=order_id,
                client_order_id=client_order_id,
                signal_id="",
                ticker=_extract_ticker(response),
                side=str(response.get("side") or ""),
                action=str(response.get("action") or ""),
                count=int(response.get("count") or 0),
                yes_price=int(response.get("yes_price") or 0),
                created_at=utc_now_iso(),
            )

        updated = existing.model_copy(
            update={
                "order_id": order_id or existing.order_id,
                "client_order_id": client_order_id or existing.client_order_id,
                "signal_id": existing.signal_id,
                "ticker": _extract_ticker(response) or existing.ticker,
                "side": str(response.get("side") or existing.side),
                "action": str(response.get("action") or existing.action),
                "count": int(response.get("count") or existing.count or 0),
                "yes_price": int(response.get("yes_price") or existing.yes_price or 0),
                "status": _extract_status(response) or existing.status,
                "last_response": response,
                "updated_at": utc_now_iso(),
            }
        )
        self._upsert(updated)
        return updated

    def update_from_ws_message(self, message: dict) -> TrackedOrder | None:
        payload = dict(message or {})
        order_id = str(payload.get("order_id") or "")
        client_order_id = str(payload.get("client_order_id") or "")
        if not order_id and not client_order_id:
            return None

        existing = self.find(order_id=order_id, client_order_id=client_order_id)
        if existing is None:
            existing = TrackedOrder(created_at=utc_now_iso())

        updated = existing.model_copy(
            update={
                "order_id": order_id or existing.order_id,
                "client_order_id": client_order_id or existing.client_order_id,
                "signal_id": existing.signal_id,
                "ticker": str(payload.get("ticker") or existing.ticker),
                "side": str(payload.get("side") or existing.side),
                "action": str(payload.get("action") or existing.action),
                "count": _safe_int(payload.get("initial_count_fp") or payload.get("count") or existing.count),
                "yes_price": _price_to_int(payload.get("yes_price") or payload.get("yes_price_dollars") or existing.yes_price),
                "status": str(payload.get("status") or existing.status),
                "last_response": payload,
                "updated_at": utc_now_iso(),
            }
        )
        self._upsert(updated)
        return updated

    def find(self, *, order_id: str = "", client_order_id: str = "") -> TrackedOrder | None:
        for order in self.ledger.orders:
            if order_id and order.order_id == order_id:
                return order
            if client_order_id and order.client_order_id == client_order_id:
                return order
        return None

    def _upsert(self, tracked: TrackedOrder) -> None:
        replaced = False
        orders: list[TrackedOrder] = []
        for order in self.ledger.orders:
            if tracked.order_id and order.order_id == tracked.order_id:
                orders.append(tracked)
                replaced = True
            elif tracked.client_order_id and order.client_order_id == tracked.client_order_id:
                orders.append(tracked)
                replaced = True
            else:
                orders.append(order)
        if not replaced:
            orders.append(tracked)
        self.ledger = OrderLedger(orders=orders, updated_at=utc_now_iso())
        self._save()

    def _save(self) -> None:
        atomic_write_json(self.path, self.ledger.model_dump())


def _extract_order_id(response: dict) -> str:
    return str(
        response.get("order_id")
        or response.get("id")
        or (response.get("order") or {}).get("order_id")
        or (response.get("order") or {}).get("id")
        or ""
    )


def _extract_client_order_id(response: dict) -> str:
    return str(
        response.get("client_order_id")
        or (response.get("order") or {}).get("client_order_id")
        or ""
    )


def _extract_status(response: dict) -> str:
    return str(response.get("status") or (response.get("order") or {}).get("status") or "")


def _extract_ticker(response: dict) -> str:
    return str(response.get("ticker") or (response.get("order") or {}).get("ticker") or "")


def _safe_int(value) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _price_to_int(value) -> int:
    try:
        if isinstance(value, str) and "." in value:
            return int(round(float(value) * 100))
        return int(float(value))
    except (TypeError, ValueError):
        return 0
