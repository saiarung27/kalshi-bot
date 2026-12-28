# Kalshi Research Bot

> **Status: personal research scaffold — not a product, and not financial advice.** This is one person's experimental Kalshi integration code. It contains live-order paths: if you configure real credentials and run live commands, real orders and real losses are possible. Use demo/paper mode first, read the live-readiness docs below, and do not rely on this code to trade. No license is granted for this repository; all rights are reserved unless a license file is added later.

Python scaffold for building a Kalshi-native research and trading bot using the same high-level architecture as this Polymarket project: config -> auth -> market data clients -> strategy engine -> execution layer.

This repo is designed for research-first integration work:

- verify Kalshi REST authentication
- connect to Kalshi WebSockets
- normalize market and ticker data
- run strategy logic against a portable internal schema
- leave execution guarded behind a thin interface

## Why A Separate Repo

Kalshi is similar enough to reuse the bot architecture, but different enough that we should not force it into the Polymarket codebase:

- authentication is RSA-PSS signed headers, not wallet/CLOB auth
- market identifiers are market tickers, not token IDs
- orderbook semantics differ from Polymarket
- demo and production endpoints are first-class
- historical data is split from live data behind cutoff-based routing

That means we can reuse the orchestration pattern, persistence style, and strategy interface, while replacing venue-specific clients and normalization.

## Repo Layout

```text
kalshi-research-bot/
├── docs/
│   └── INTEGRATION_RESEARCH.md
├── scripts/
│   └── smoke_test.py
├── src/kalshi_bot/
│   ├── clients/
│   │   ├── rest.py
│   │   └── websocket.py
│   ├── strategies/
│   │   ├── base.py
│   │   └── research.py
│   ├── utils/
│   │   └── persistence.py
│   ├── auth.py
│   ├── config.py
│   ├── engine.py
│   ├── models.py
│   └── __init__.py
├── .env.example
├── main.py
└── pyproject.toml
```

## Quick Start

```bash
cd kalshi-research-bot
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
cp .env.example .env
python scripts/smoke_test.py
python scripts/auth_check.py
python scripts/demo_orders.py preview --ticker YOUR-TICKER
python scripts/reconcile_orders.py
python scripts/refresh_positions.py
python scripts/demo_sync.py
python scripts/stream_user_activity.py
python scripts/paper_health_check.py
python scripts/live_readiness_check.py
python scripts/live_observe.py
python scripts/observe_blocker_report.py --limit 500 --top 6 --windows 15,60,240
python scripts/observe_near_miss_report.py --limit 500 --top 8 --minutes 240
python scripts/observe_near_miss_graduations.py --limit 500 --top 8 --minutes 240
python scripts/observe_near_miss_families.py --limit 500 --top 8 --minutes 240
python scripts/observe_near_miss_family_memory.py --top 10
python scripts/observe_near_miss_family_history.py --top 10
python scripts/rebuild_observe_near_miss_family_memory.py --limit 1000
python scripts/live_order_readiness_check.py --ticker YOUR-TICKER --yes-price 1
python scripts/live_kill_switch.py --with-account
python scripts/assist_live_queue.py --top 3 --preview-top 1
python scripts/signal_journal.py --limit 50
python scripts/signal_outcomes.py --limit 200
python scripts/signal_bucket_report.py --limit 500
python scripts/live_small_order.py --ticker YOUR-TICKER --yes-price 50
python main.py observe
python main.py observe-stream
python main.py paper
```

## Environment

Use demo keys first.

```env
KALSHI_ENV=demo
KALSHI_API_KEY_ID=your-key-id
KALSHI_PRIVATE_KEY_PATH=/absolute/path/to/private.key
```

Observe-only startup without keys:

```env
BOT_MODE=observe
KALSHI_ENV=demo
OBSERVE_POLL_SECONDS=30
OBSERVE_MAX_CYCLES=0
OBSERVE_LOG_PATH=data/observe_runs.jsonl
```

Then run:

```bash
python main.py observe
```

If Kalshi allows unauthenticated market reads on the selected endpoint, the bot will continuously print scan summaries. If the endpoint rejects unauthenticated access, the bot will stop cleanly and wait for API keys.

Observe summaries are also appended to `data/observe_runs.jsonl` for later review.

For authenticated stream-driven observe mode:

```bash
python scripts/live_observe.py
```

That launcher:

- runs live readiness preflight first
- refuses to start if readiness fails
- keeps orders disabled
- starts the authenticated user stream monitor if enabled
- runs the market observe loop from WebSocket ticker updates instead of polling
- can enrich the top observe candidates with live orderbook depth before reranking them

Helpful live-observe tuning:

```env
OBSERVE_ORDERBOOK_ENRICH_TOP_N=12
OBSERVE_MAX_MARKETS_PER_EVENT=2
OBSERVE_TRUSTED_EVENT_BONUS_SLOTS=1
OBSERVE_AVOID_EVENT_PENALTY_SLOTS=1
OBSERVE_PREFER_MAX_TITLE_LEGS=4
OBSERVE_LIQUIDITY_MEMORY_PATH=data/observe_liquidity_memory.json
OBSERVE_LIQUIDITY_MEMORY_MARKET_WEIGHT=1.0
OBSERVE_LIQUIDITY_MEMORY_EVENT_WEIGHT=0.7
OBSERVE_TRADABLE_FAMILY_BONUS_WEIGHT=1.5
LIVE_ASSIST_TRADABLE_FAMILY_SCORE_WEIGHT=25
```

Those knobs control the tracked-market universe too:

- `OBSERVE_MAX_MARKETS_PER_EVENT` sets the base per-event cap during reseeds
- `OBSERVE_TRUSTED_EVENT_BONUS_SLOTS` lets event families with positive liquidity and execution memory keep a slightly larger share of the tracked watchlist
- `OBSERVE_AVOID_EVENT_PENALTY_SLOTS` reduces room for event families that have accumulated blocked or degraded execution memory
- `OBSERVE_PREFER_MAX_TITLE_LEGS` nudges selection toward simpler contracts instead of overloaded combo titles
- the liquidity-memory settings persist and weight the market and event-family memory used in observe ranking, alerts, and reseeds
- `OBSERVE_TRADABLE_FAMILY_BONUS_WEIGHT` increases reseed room for event families that repeatedly show real tradable books and decent execution follow-through
- `LIVE_ASSIST_TRADABLE_FAMILY_SCORE_WEIGHT` lets the assisted queue rank candidates from proven tradable families ahead of otherwise similar watchlist names

Live risk rails do not block observe-only mode. They only block new live entries.

## Paper Trading

Paper mode simulates YES-side entries and exits using live market reads.

- entries fill at the current `yes_ask` when available
- entries include configurable slippage and fees
- exits fill off `yes_bid` with configurable slippage and fees
- portfolio state is persisted to `data/paper_state.json`
- simulated trades are appended to `data/paper_trades.jsonl`
- exits are triggered by profit target, stop loss, or max hold cycles
- stop-loss exits place the ticker into a configurable cooldown window

Suggested settings:

```env
BOT_MODE=paper
PAPER_STARTING_CASH=1000
PAPER_ALLOCATION_PER_TRADE=100
PAPER_MAX_OPEN_POSITIONS=3
PAPER_MAX_ENTRY_PRICE=0.80
PAPER_MAX_SPREAD=0.10
PAPER_PROFIT_TAKE_PCT=0.12
PAPER_STOP_LOSS_PCT=0.08
PAPER_MAX_HOLD_CYCLES=6
PAPER_STOP_LOSS_COOLDOWN_CYCLES=3
PAPER_POLL_SECONDS=30
```

Run it with:

```bash
python main.py paper
```

## Auth And Order Readiness

When your demo keys are in `.env`, you can test the authenticated surface without enabling the bot:

```bash
python scripts/auth_check.py
```

That script checks:

- signed REST authentication
- portfolio balance access
- portfolio positions access

For order wiring, use preview mode first:

```bash
python scripts/demo_orders.py preview --ticker YOUR-TICKER
```

That prints:

- the market snapshot
- the current orderbook snapshot
- the exact create-order payload

It does not submit by default. Submission is explicitly gated:

```bash
python scripts/demo_orders.py preview --ticker YOUR-TICKER --submit
```

Additional authenticated order operations:

```bash
python scripts/demo_orders.py list-orders --limit 10
python scripts/demo_orders.py get-order --order-id YOUR_ORDER_ID
python scripts/demo_orders.py cancel-order --order-id YOUR_ORDER_ID
python scripts/demo_orders.py reconcile
python scripts/demo_orders.py positions
python scripts/demo_orders.py sync
```

Useful `.env` knobs for the preview helper:

```env
ORDER_PREVIEW_TICKER=
ORDER_PREVIEW_SIDE=yes
ORDER_PREVIEW_ACTION=buy
ORDER_PREVIEW_COUNT=1
ORDER_PREVIEW_MAX_COST=100
ORDER_PREVIEW_YES_PRICE=50
ORDER_PREVIEW_TIME_IN_FORCE=immediate_or_cancel
ORDER_PREVIEW_IDEMPOTENCY_KEY=
ORDER_LOG_PATH=data/order_responses.jsonl
ORDER_LEDGER_PATH=data/order_ledger.json
POSITION_LEDGER_PATH=data/position_ledger.json
```

If `ORDER_PREVIEW_IDEMPOTENCY_KEY` is set, the helper derives a stable `client_order_id` from the order fingerprint plus that key, which makes repeated submissions safer and easier to trace. All authenticated order responses are appended to `data/order_responses.jsonl`, locally tracked orders are persisted in `data/order_ledger.json`, and refreshed demo holdings are persisted in `data/position_ledger.json`.

## Live Risk Rails

Live entry commands are additionally gated by a persistent risk manager.

- kill switch for new entries
- minimum balance requirement
- daily realized loss cap
- max total exposure
- max per-ticker exposure
- max open orders

Suggested settings:

```env
LIVE_MIN_BALANCE_DOLLARS=25
LIVE_DAILY_LOSS_CAP_DOLLARS=25
LIVE_MAX_TOTAL_EXPOSURE_DOLLARS=25
LIVE_MAX_TICKER_EXPOSURE_DOLLARS=10
LIVE_MAX_OPEN_ORDERS=1
LIVE_RISK_STATE_PATH=data/live_risk_state.json
```

Inspect current state:

```bash
python scripts/live_kill_switch.py --with-account
```

Enable the kill switch:

```bash
python scripts/live_kill_switch.py --enable --reason "manual stop"
```

Disable the kill switch:

```bash
python scripts/live_kill_switch.py --disable --reason "resume after review"
```

## Assisted Live Queue

The assisted queue turns recent observe candidates into a human-reviewed shortlist.

- ranks recent candidates from the observe delta feed
- enriches them with current market and orderbook snapshots
- attaches current live risk status
- prints exact preview and submit commands for each ticker
- never auto-submits

Run it like this:

```bash
python scripts/assist_live_queue.py --top 5 --preview-top 1
```

Useful settings:

```env
LIVE_ASSIST_QUEUE_WINDOW_MINUTES=30
LIVE_ASSIST_QUEUE_LOG_PATH=data/live_assist_queue.jsonl
LIVE_ASSIST_ONLY_TRADEABLE=true
LIVE_ASSIST_REQUIRE_EXECUTION_HISTORY=true
LIVE_ASSIST_MAX_IMPLIED_YES_ASK=0.95
LIVE_ASSIST_MAX_SPREAD=0.10
LIVE_ASSIST_MIN_TOP_BOOK_CONTRACTS=10
LIVE_ASSIST_MIN_DEPTH_CONTRACTS=25
LIVE_ASSIST_DEPTH_WINDOW_CENTS=2
LIVE_ASSIST_MIN_EXECUTION_SAMPLES=3
LIVE_ASSIST_MIN_EXECUTION_SCORE=0.15
LIVE_ASSIST_MIN_TRADABLE_FAMILY_SCORE=0.10
SIGNAL_JOURNAL_PATH=data/signal_journal.jsonl
```

By default the assisted queue suppresses names whose live orderbook still fails basic execution checks:

- real YES bid present
- implied YES ask present from the NO side of book
- spread inside the configured band
- enough bid support to make a small exit plausible
- enough top-of-book size on both sides
- enough cumulative depth within the configured cent window

And a candidate only becomes `live_capable=yes` when it also clears the historical execution gate:

- enough execution-history samples
- enough execution score
- enough tradable-family score

If you want to inspect blocked names anyway:

```bash
python scripts/assist_live_queue.py --top 5 --include-untradeable
```

## Operator Dashboard

The operator dashboard gives you one place to watch the current queue, near-promotion names, and closest live-capable candidates.

Snapshot view:

```bash
python scripts/operator_dashboard.py --top 5
```

Refreshing control-panel view:

```bash
python scripts/operator_dashboard_watch.py --top 5 --interval 10
```

That watch loop:

- refreshes the merged dashboard every N seconds
- highlights material changes since the last refresh
- appends structured change events to `data/operator_dashboard_events.jsonl`

Review recent dashboard changes with:

```bash
python scripts/operator_dashboard_events.py --minutes 60 --top 20
```

Compact operator pulse view:

```bash
python scripts/operator_pulse.py --minutes 60 --event-top 8
```

That pulse view combines the current queue leaders with the most important recent dashboard changes, ranked by operator priority. It also emits an `Attention board` that synthesizes:

- current queue leadership
- near-promotion presence
- closeness to live-capable
- recent dashboard-change intensity

Attention alert loop:

```bash
python scripts/operator_attention_watch.py --top 5 --interval 15
```

That watcher:

- builds the same attention board as `operator_pulse.py`
- emits only names above the configured attention threshold
- dedupes repeated alerts across cycles
- appends alerts to `data/operator_attention_alerts.jsonl`

Review recent attention alerts with:

```bash
python scripts/operator_attention_alerts.py --minutes 120 --top 8
```

Review attention trends with:

```bash
python scripts/operator_attention_trends.py --minutes 240 --top 8
```

Watch for strengthening or fading attention trends:

```bash
python scripts/operator_attention_trend_watch.py --minutes 240 --interval 20
```

Review recent trend alerts with:

```bash
python scripts/operator_attention_trend_alerts.py --minutes 240 --top 8
```

Combined attention overview:

```bash
python scripts/operator_attention_overview.py --minutes 240 --top 8
```

Refreshing combined overview:

```bash
python scripts/operator_attention_overview_watch.py --minutes 240 --interval 20
```

Review combined overview change events:

```bash
python scripts/operator_attention_overview_events.py --minutes 240 --top 20
```

Unified operator control center:

```bash
python scripts/operator_control_center.py --minutes 240 --top 5
```

Refreshing control center:

```bash
python scripts/operator_control_center_watch.py --minutes 240 --interval 20
```

Review control-center change events:

```bash
python scripts/operator_control_center_events.py --minutes 240 --top 20
```

Compact control-center pulse:

```bash
python scripts/operator_control_center_pulse.py --minutes 240 --top 5
```

Refreshing control-center pulse:

```bash
python scripts/operator_control_center_pulse_watch.py --minutes 240 --interval 20
```

Review control-center pulse events:

```bash
python scripts/operator_control_center_pulse_events.py --minutes 240 --top 20
```

Top-level operator brief:

```bash
python scripts/operator_brief.py --minutes 240 --top 5
```

Refreshing operator brief:

```bash
python scripts/operator_brief_watch.py --minutes 240 --interval 20
```

Review operator brief events:

```bash
python scripts/operator_brief_events.py --minutes 240 --top 20
```

Suggested next operator actions:

```bash
python scripts/operator_next_actions.py --minutes 240 --top 5
```

Refreshing next-actions checklist:

```bash
python scripts/operator_next_actions_watch.py --minutes 240 --interval 20
```

Review next-actions events:

```bash
python scripts/operator_next_actions_events.py --minutes 240 --top 20
```

Unified chronological operator timeline:

```bash
python scripts/operator_timeline.py --minutes 240 --top 40
```

Useful filters:

```bash
python scripts/operator_timeline.py --feed attention --minutes 120
python scripts/operator_timeline.py --ticker KXMVECROSSCATEGORY --minutes 240
```

Refreshing chronological operator timeline:

```bash
python scripts/operator_timeline_watch.py --minutes 240 --interval 20
```

Review timeline change events:

```bash
python scripts/operator_timeline_events.py --minutes 240 --top 20
```

Compact timeline pulse:

```bash
python scripts/operator_timeline_pulse.py --minutes 240 --top 8 --event-top 8
```

Refreshing compact timeline pulse:

```bash
python scripts/operator_timeline_pulse_watch.py --minutes 240 --interval 20
```

Review timeline pulse events:

```bash
python scripts/operator_timeline_pulse_events.py --minutes 240 --top 20
```

Focused ticker shortlist from the timeline:

```bash
python scripts/operator_timeline_focus.py --minutes 240 --top 8
```

Refreshing focused timeline shortlist:

```bash
python scripts/operator_timeline_focus_watch.py --minutes 240 --interval 20
```

Review focused timeline events:

```bash
python scripts/operator_timeline_focus_events.py --minutes 240 --top 20
```

Combined timeline overview:

```bash
python scripts/operator_timeline_overview.py --minutes 240 --top 8 --event-top 8
```

Refreshing combined timeline overview:

```bash
python scripts/operator_timeline_overview_watch.py --minutes 240 --interval 20
```

Review combined timeline overview events:

```bash
python scripts/operator_timeline_overview_events.py --minutes 240 --top 20
```

Top-level mission control across control-center and timeline:

```bash
python scripts/operator_mission_control.py --minutes 240 --top 6 --event-top 6
```

Refreshing top-level mission control:

```bash
python scripts/operator_mission_control_watch.py --minutes 240 --interval 20
```

Review mission-control events:

```bash
python scripts/operator_mission_control_events.py --minutes 240 --top 20
```

Compact mission-control pulse:

```bash
python scripts/operator_mission_control_pulse.py --minutes 240 --top 6 --event-top 8
```

Refreshing compact mission-control pulse:

```bash
python scripts/operator_mission_control_pulse_watch.py --minutes 240 --interval 20
```

Review mission-control pulse events:

```bash
python scripts/operator_mission_control_pulse_events.py --minutes 240 --top 20
```

Concise operator handoff:

```bash
python scripts/operator_handoff.py --minutes 240 --top 5 --event-top 6
```

Compact handoff pulse:

```bash
python scripts/operator_handoff_pulse.py --minutes 240 --top 5 --event-top 6
```

Refreshing handoff pulse:

```bash
python scripts/operator_handoff_pulse_watch.py --minutes 240 --interval 20
```

Review handoff pulse events:

```bash
python scripts/operator_handoff_pulse_events.py --minutes 240 --top 20
```

Evaluate the full first-live-order checklist for one ticker:

```bash
python scripts/first_live_order_check.py --ticker YOUR-TICKER --side yes --price 20 --max-cost 1000
```

Refreshing operator handoff:

```bash
python scripts/operator_handoff_watch.py --minutes 240 --interval 20
```

Review operator handoff events:

```bash
python scripts/operator_handoff_events.py --minutes 240 --top 20
```

Helpful setting:

```env
OPERATOR_DASHBOARD_EVENT_LOG_PATH=data/operator_dashboard_events.jsonl
OPERATOR_ATTENTION_ALERT_LOG_PATH=data/operator_attention_alerts.jsonl
OPERATOR_ATTENTION_MIN_SCORE=60
OPERATOR_TIMELINE_LOG_PATH=data/operator_timeline_events.jsonl
OPERATOR_TIMELINE_PULSE_LOG_PATH=data/operator_timeline_pulse_events.jsonl
OPERATOR_TIMELINE_FOCUS_LOG_PATH=data/operator_timeline_focus_events.jsonl
OPERATOR_TIMELINE_OVERVIEW_LOG_PATH=data/operator_timeline_overview_events.jsonl
OPERATOR_MISSION_CONTROL_LOG_PATH=data/operator_mission_control_events.jsonl
OPERATOR_MISSION_CONTROL_PULSE_LOG_PATH=data/operator_mission_control_pulse_events.jsonl
OPERATOR_HANDOFF_LOG_PATH=data/operator_handoff_events.jsonl
OPERATOR_HANDOFF_PULSE_LOG_PATH=data/operator_handoff_pulse_events.jsonl
```

## Signal Journal

The signal journal ties assisted/live actions back to the exact signal context.

- assisted queue candidates are logged with signal IDs
- blocked live order attempts are logged
- live previews are logged
- live submissions are logged with post-submit sync when they occur

Inspect it with:

```bash
python scripts/signal_journal.py --limit 50
python scripts/signal_journal.py --ticker YOUR-TICKER
python scripts/signal_journal.py --stage live_order_preview
```

And for a compact signal-to-outcome view:

```bash
python scripts/signal_outcomes.py --limit 200
```

For bucketed analytics by edge, confidence, execution quality, and tradeability:

```bash
python scripts/signal_bucket_report.py --limit 500
```

After you submit demo orders, reconcile local state with:

```bash
python scripts/reconcile_orders.py
```

That refreshes tracked orders from Kalshi, updates the local ledger, and prints any status transitions.

## Manual Live Test

This repo does not run autonomous live trading from `main.py live`.
The only supported real-money path is a hard-capped manual test:

```bash
python scripts/live_small_order.py --ticker YOUR-TICKER --yes-price 50
```

That command:

- runs live readiness preflight first
- runs ticker-specific live order readiness second
- refuses to run unless `KALSHI_ENV=prod`
- enforces `--count 1`
- enforces a max spend cap from `LIVE_ORDER_MAX_COST_CENTS`
- optionally enforces a single ticker from `LIVE_ORDER_ALLOWLIST_TICKER`
- previews the exact payload before submission
- requires both `--submit` and `LIVE_ORDER_SUBMIT_ENABLED=true` to actually send the order
- runs a post-submit sync immediately if the order is sent

Useful `.env` knobs:

```env
LIVE_ORDER_MAX_COST_CENTS=1000
LIVE_ORDER_ALLOWLIST_TICKER=
LIVE_ORDER_SUBMIT_ENABLED=false
```

To refresh only the local position view:

```bash
python scripts/refresh_positions.py
```

That uses Kalshi's authenticated `GET /portfolio/positions` endpoint as the source of truth and correlates positions with tracked local order IDs.

For the full operator refresh cycle:

```bash
python scripts/demo_sync.py
```

That runs:

- order reconciliation
- position refresh
- a compact portfolio summary with tracked orders, changed statuses, open positions, exposure, fees, and realized PnL

## Live Readiness

Before any real-money live trading, run:

```bash
python scripts/live_readiness_check.py
```

This performs a non-ordering preflight against the currently configured environment:

- authenticated credentials present
- `GET /account/limits`
- `GET /portfolio/balance`
- `GET /portfolio/positions`
- authenticated WebSocket handshake and subscribe response

It returns JSON with a final `ready_for_live_trading` flag. The flag only turns `true` when all checks pass and `KALSHI_ENV=prod`.

## Real-Time User Stream

Once your authenticated keys are configured, you can watch order and position changes in near real time:

```bash
python scripts/stream_user_activity.py
```

Optional market filter:

```bash
python scripts/stream_user_activity.py --market-ticker YOUR-TICKER
```

This subscribes to:

- `user_orders`
- `market_positions`
- `fill` by default

Incoming events are appended to `data/user_stream_events.jsonl`, and relevant `user_order` / `market_position` updates are folded into the local order and position ledgers.

## Ops Pieces Ported From Poly

This repo now also carries a few of the strongest operational patterns from the Polymarket bot:

- rotating runtime logs in `logs/kalshi_bot.log`
- paper execution telemetry in `data/paper_telemetry.jsonl`
- a health-check script for recent runtime/log/telemetry state

Run the health check with:

```bash
python scripts/paper_health_check.py
```

## Current Scope

Implemented now:

- config loading
- RSA-PSS request signing
- REST client for markets, events, orderbook, balance
- authenticated balance, positions, and create-order helpers
- authenticated order fetch, list, cancel, and response logging helpers
- local order ledger and reconciliation helpers
- local position ledger refreshed from authenticated portfolio positions
- single-command demo sync summary for orders and positions
- authenticated real-time user stream for orders, positions, and fills
- authenticated WebSocket handshake and subscribe messages
- normalization into internal market snapshot models
- research strategy example
- paper portfolio and simulated order flow
- auth check and demo order operator scripts
- smoke test script

## Guardrails

Before moving this bot further toward live trading, read:

- [docs/LIVE_READINESS_PLAN.md](docs/LIVE_READINESS_PLAN.md)
- [docs/POLYMARKET_LESSONS_CHECKLIST.md](docs/POLYMARKET_LESSONS_CHECKLIST.md)

The second file is especially important. It turns the hard lessons from the Polymarket bot into a concrete checklist so we do not repeat the same mistakes around mode isolation, state drift, executability, artifact contamination, and live rollout discipline.

Not implemented yet:

- live risk manager
- backtester
- dashboard
- historical/live merge router

## Official Docs Used

- https://docs.kalshi.com/
- https://docs.kalshi.com/getting_started/api_keys
- https://docs.kalshi.com/getting_started/quick_start_authenticated_requests
- https://docs.kalshi.com/getting_started/quick_start_websockets
- https://docs.kalshi.com/api-reference/market/get-market-orderbook
- https://docs.kalshi.com/getting_started/historical_data
