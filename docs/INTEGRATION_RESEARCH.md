# Kalshi Integration Research

This document maps Kalshi's official API model onto the current Polymarket bot architecture and calls out the parts we can reuse directly versus the parts we should replace.

## Bottom Line

Yes, we can build a similar Kalshi bot using the current architecture.

The reusable pieces are:

- central config loading
- orchestrator/engine pattern
- strategy interface and opportunity pipeline
- persistence helpers
- risk and execution abstractions

The venue-specific pieces that must be rewritten are:

- authentication
- market normalization
- websocket ingestion
- orderbook interpretation
- execution adapter
- historical/live data routing

## What Kalshi Official Docs Confirm

### 1. Authentication model is completely different

Kalshi REST requests use RSA-PSS signed headers:

- `KALSHI-ACCESS-KEY`
- `KALSHI-ACCESS-TIMESTAMP`
- `KALSHI-ACCESS-SIGNATURE`

The signature is built from:

- `timestamp + HTTP_METHOD + path_without_query`

Source:

- https://docs.kalshi.com/getting_started/api_keys
- https://docs.kalshi.com/getting_started/quick_start_authenticated_requests

Architectural impact:

- our current `Config` pattern still works
- our current Polymarket wallet/CLOB auth code does not transfer
- signing should live in a dedicated auth helper and stay out of strategy logic

### 2. WebSockets still require authentication

Kalshi's WebSocket endpoint requires authenticated handshake headers, even for public market-data channels.

Production:

- `wss://api.elections.kalshi.com/trade-api/ws/v2`

Demo:

- `wss://demo-api.kalshi.co/trade-api/ws/v2`

Handshake signing uses:

- `timestamp + "GET" + "/trade-api/ws/v2"`

Useful channels:

- public-style channels over authenticated connection: `ticker`, `trade`, `market_lifecycle_v2`
- private channels: `fill`, `market_positions`, `order_group_updates`

Source:

- https://docs.kalshi.com/getting_started/quick_start_websockets
- https://docs.kalshi.com/websockets

Architectural impact:

- our current live stream layer concept transfers well
- the subscription wire format and auth layer need replacement
- a shared websocket cache for ticker/orderbook state still makes sense

### 3. Market identifiers are different

Kalshi uses market tickers such as `FED-23DEC-T3.00`, not Polymarket token IDs.

Architectural impact:

- the engine should standardize on `market_ticker`
- any token-id-centric storage or execution code cannot be copied as-is

### 4. Orderbook semantics are not identical

Kalshi's orderbook endpoint returns bid books for both yes and no sides, and the docs explicitly note that asks are implied by the binary complement.

Source:

- https://docs.kalshi.com/api-reference/market/get-market-orderbook
- https://docs.kalshi.com/getting_started/orderbook_responses

Architectural impact:

- spread and executable-price calculations must be venue-aware
- we should normalize yes/no ladders into our own internal quote model before strategy evaluation

### 5. Historical data has to be routed explicitly

Kalshi now separates live and historical data. Docs say the live tier targets roughly a 3-month window, and older data must be fetched from `/historical/...` endpoints after consulting `GET /historical/cutoff`.

Source:

- https://docs.kalshi.com/getting_started/historical_data

Architectural impact:

- a backfill or analytics bot needs a data router
- a live-only bot can start without that layer, but research and backtesting should include it early

### 6. FIX exists, but it is not required for v1

Kalshi also documents FIX connectivity, with distinct order-entry, drop-copy, and retransmission sessions. This is useful later if we need lower-latency execution or institutional-style recovery, but it is not necessary for a first REST/WebSocket trading bot.

Source:

- https://docs.kalshi.com/fix/connectivity

Architectural impact:

- start with REST + WebSocket
- keep execution behind an interface so FIX can be swapped in later

## Architecture Mapping From Current Repo

### Directly portable ideas

- `utils/config.py` -> keep centralized environment-driven settings
- `bot/engine.py` -> keep venue-agnostic orchestration
- strategy modules -> keep strategy interface and scoring flow
- `utils/persistence.py` -> reuse atomic writes
- telemetry pattern -> reuse execution and health logs

### Rewrite for Kalshi

- `bot/polymarket_client.py` -> replace with Kalshi REST market client
- `bot/polymarket_live_client.py` -> replace with Kalshi authenticated client
- `bot/whale_market_stream.py` -> replace with Kalshi websocket manager
- Polymarket executor -> replace with Kalshi order adapter
- market parsers -> replace with Kalshi market normalization

## Recommended Build Order

1. Auth signer and signed REST wrapper
2. Market discovery and normalized snapshot schema
3. WebSocket ticker stream with subscription manager
4. Paper executor and risk manager
5. First portable strategies
6. Live order placement and fill reconciliation
7. Historical router for research and backtests

## Strategy Portability Assessment

Most of the current strategy code is not portable line-for-line, but several strategy categories are portable conceptually:

- dislocation/microstructure scans
- event-family inconsistencies
- near-resolution repricing
- liquidity-aware mean reversion

Less portable without major redesign:

- whale-copy behavior that depends on Polymarket-specific wallet visibility
- anything that assumes Polymarket token/order semantics

Inference:

Kalshi can support a strong research bot and likely a live bot, but the edge sources should shift toward market microstructure, cross-market consistency, settlement timing, and venue-specific liquidity behavior rather than Polymarket whale replication.

## Practical Recommendation

Build Kalshi as a sibling repo, not as a branch of the Polymarket venue code.

That gives us:

- cleaner auth boundaries
- less accidental coupling to Polymarket token models
- easier testing against Kalshi demo
- a path to extracting a venue-agnostic core later if both bots mature

