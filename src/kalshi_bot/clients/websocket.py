from __future__ import annotations

import asyncio
import json
import ssl
from typing import Iterable, Sequence

import certifi
from websockets.asyncio.client import connect

from kalshi_bot.auth import KalshiRequestSigner
from kalshi_bot.config import settings


class KalshiWebSocketClient:
    def __init__(self) -> None:
        self.ws_url = settings.ws_url
        self.timeout = settings.ws_timeout_seconds
        self.signer = KalshiRequestSigner()
        self.ssl_context = ssl.create_default_context(cafile=certifi.where())

    async def stream(self, *, channels: Sequence[str], market_tickers: Iterable[str] | None = None):
        if not self.signer.configured():
            raise RuntimeError("WebSocket connection requires Kalshi API credentials")

        headers = self.signer.sign("GET", "/trade-api/ws/v2").as_dict()
        async with connect(
            self.ws_url,
            additional_headers=headers,
            open_timeout=self.timeout,
            ssl=self.ssl_context,
        ) as websocket:
            subscribe_msg = {"id": 1, "cmd": "subscribe", "params": {"channels": list(channels)}}
            tickers = [ticker for ticker in (market_tickers or []) if ticker]
            if tickers:
                subscribe_msg["params"]["market_tickers"] = tickers

            await websocket.send(json.dumps(subscribe_msg))

            async for message in websocket:
                yield json.loads(message)

    async def stream_tickers(self, market_tickers: Iterable[str] | None = None):
        async for message in self.stream(channels=["ticker"], market_tickers=market_tickers):
            yield message

    async def stream_user_activity(
        self,
        *,
        market_tickers: Iterable[str] | None = None,
        include_fills: bool = True,
    ):
        channels = ["user_orders", "market_positions"]
        if include_fills:
            channels.append("fill")
        async for message in self.stream(channels=channels, market_tickers=market_tickers):
            yield message

    def consume_tickers(self, market_tickers: Iterable[str] | None = None) -> None:
        async def _run() -> None:
            async for message in self.stream_tickers(market_tickers):
                print(json.dumps(message, indent=2))

        asyncio.run(_run())

    def consume_user_activity(
        self,
        *,
        market_tickers: Iterable[str] | None = None,
        include_fills: bool = True,
    ) -> None:
        async def _run() -> None:
            async for message in self.stream_user_activity(
                market_tickers=market_tickers,
                include_fills=include_fills,
            ):
                print(json.dumps(message, indent=2))

        asyncio.run(_run())
