from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

import httpx

from kalshi_bot.auth import KalshiRequestSigner
from kalshi_bot.config import settings
from kalshi_bot.models import v2_count_str


class KalshiRestClient:
    SIGNING_PREFIX = "/trade-api/v2"

    def __init__(self) -> None:
        self.base_url = settings.rest_base_url
        self.timeout = settings.request_timeout_seconds
        self.signer = KalshiRequestSigner()
        self.client = httpx.Client(
            base_url=self.base_url,
            timeout=self.timeout,
            headers={"Accept": "application/json", "User-Agent": "kalshi-research-bot/0.1.0"},
        )

    def is_authenticated(self) -> bool:
        return self.signer.configured()

    def _headers_for(self, method: str, path: str) -> dict[str, str]:
        if not self.is_authenticated():
            return {}
        signing_path = self._signing_path(path)
        return self.signer.sign(method=method, path=signing_path).as_dict()

    def _signing_path(self, path: str) -> str:
        clean_path = path.split("?", 1)[0]
        if clean_path.startswith(self.SIGNING_PREFIX):
            return clean_path
        if clean_path.startswith("/"):
            return f"{self.SIGNING_PREFIX}{clean_path}"
        return f"{self.SIGNING_PREFIX}/{clean_path}"

    def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        query = f"?{urlencode(params, doseq=True)}" if params else ""
        signed_path = f"{path}{query}"
        response = self.client.request(
            method=method,
            url=signed_path,
            headers=self._headers_for(method, signed_path),
            json=json_body,
        )
        response.raise_for_status()
        return response.json()

    def close(self) -> None:
        self.client.close()

    def get_events(self, *, limit: int = 25, status: str = "open", with_nested_markets: bool = True) -> list[dict]:
        payload = self._request(
            "GET",
            "/events",
            {
                "limit": limit,
                "status": status,
                "with_nested_markets": str(with_nested_markets).lower(),
            },
        )
        return payload.get("events", payload if isinstance(payload, list) else [])

    def get_markets(self, *, limit: int = 25, status: str = "open", cursor: str | None = None) -> dict:
        params: dict[str, Any] = {"limit": limit, "status": status}
        if cursor:
            params["cursor"] = cursor
        payload = self._request("GET", "/markets", params)
        return payload

    def get_markets_list(self, *, limit: int = 25, status: str = "open", cursor: str | None = None) -> list[dict]:
        payload = self.get_markets(limit=limit, status=status, cursor=cursor)
        return payload.get("markets", payload if isinstance(payload, list) else [])

    def get_markets_paginated(
        self,
        *,
        limit: int = 1000,
        status: str = "open",
        max_pages: int = 1,
    ) -> list[dict]:
        cursor: str | None = None
        combined: list[dict] = []
        page_limit = min(1000, max(1, limit))

        for _ in range(max(1, max_pages)):
            payload = self.get_markets(limit=page_limit, status=status, cursor=cursor)
            markets = payload.get("markets", payload if isinstance(payload, list) else [])
            combined.extend(markets)
            cursor = payload.get("cursor") if isinstance(payload, dict) else None
            if not cursor:
                break
        return combined

    def get_market(self, ticker: str) -> dict:
        payload = self._request("GET", f"/markets/{ticker}")
        return payload.get("market", payload)

    def get_market_orderbook(self, ticker: str) -> dict:
        return self._request("GET", f"/markets/{ticker}/orderbook")

    def get_balance(self) -> dict:
        if not self.is_authenticated():
            raise RuntimeError("Balance lookup requires Kalshi API credentials")
        return self._request("GET", "/portfolio/balance")

    def get_account_limits(self) -> dict:
        if not self.is_authenticated():
            raise RuntimeError("Account limits lookup requires Kalshi API credentials")
        return self._request("GET", "/account/limits")

    def get_positions(self) -> dict:
        if not self.is_authenticated():
            raise RuntimeError("Positions lookup requires Kalshi API credentials")
        return self._request("GET", "/portfolio/positions")

    def get_orders(self, *, limit: int = 25, status: str | None = None) -> dict:
        if not self.is_authenticated():
            raise RuntimeError("Orders lookup requires Kalshi API credentials")
        params: dict[str, Any] = {"limit": limit}
        if status:
            params["status"] = status
        return self._request("GET", "/portfolio/orders", params=params)

    def get_order(self, order_id: str) -> dict:
        if not self.is_authenticated():
            raise RuntimeError("Order lookup requires Kalshi API credentials")
        return self._request("GET", f"/portfolio/orders/{order_id}")

    def create_order(self, payload: dict[str, Any]) -> dict:
        """Submit a V2 order body (see OrderPreviewRequest.to_order_payload).

        Writes go to POST /portfolio/events/orders. The legacy
        POST /portfolio/orders returns HTTP 410 (deprecated_v1_order_endpoint)
        since June 2026 and must not be used.
        """
        if not self.is_authenticated():
            raise RuntimeError("Order creation requires Kalshi API credentials")
        return self._request("POST", "/portfolio/events/orders", json_body=payload)

    def cancel_order(self, order_id: str) -> dict:
        if not self.is_authenticated():
            raise RuntimeError("Order cancel requires Kalshi API credentials")
        return self._request("DELETE", f"/portfolio/events/orders/{order_id}")

    def amend_order(self, order_id: str, payload: dict[str, Any]) -> dict:
        """Amend a resting order (V2 body; see OrderPreviewRequest.to_amend_payload)."""
        if not self.is_authenticated():
            raise RuntimeError("Order amend requires Kalshi API credentials")
        return self._request(
            "POST", f"/portfolio/events/orders/{order_id}/amend", json_body=payload
        )

    def decrease_order(
        self,
        order_id: str,
        *,
        reduce_by: Any | None = None,
        reduce_to: Any | None = None,
    ) -> dict:
        """Reduce a resting order's size. Exactly one of reduce_by / reduce_to."""
        if not self.is_authenticated():
            raise RuntimeError("Order decrease requires Kalshi API credentials")
        if (reduce_by is None) == (reduce_to is None):
            raise ValueError("exactly one of reduce_by / reduce_to is required")
        body: dict[str, Any] = {}
        if reduce_by is not None:
            body["reduce_by"] = v2_count_str(reduce_by)
        else:
            body["reduce_to"] = v2_count_str(reduce_to)
        return self._request(
            "POST", f"/portfolio/events/orders/{order_id}/decrease", json_body=body
        )
