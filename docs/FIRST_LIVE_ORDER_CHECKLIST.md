# First Live Order Checklist

This is the operating runbook for the first tiny live order on Kalshi.

The goal is not speed. The goal is to confirm that:

- the candidate is truly tradeable
- the risk rails are working
- the order path is correct
- the post-trade tracking path is correct

We do not place the first live order unless every required item below is satisfied.

## Preconditions

### 1. Observe-only mode is healthy

The live-safe observe stack must be running cleanly.

Required:

- `scripts/live_observe.py` starts successfully
- startup explicitly shows `mode=observe-only`
- startup explicitly shows `orders_disabled=true`
- auth, balance, websocket, and risk checks all pass

Recommended command:

```bash
./.venv/bin/python scripts/live_observe.py
```

### 2. The candidate is actually tradeable now

The candidate must not be only a research or watchlist idea.

Required:

- `tradeable=yes`
- `exec=yes`
- `exit_sz > 0`
- `bid_support > 0`
- entry size is nonzero
- exit size is nonzero
- entry depth is nonzero
- exit depth is nonzero
- candidate is not marked `watchlist_only`

Recommended checks:

```bash
./.venv/bin/python scripts/assist_live_queue.py --top 5 --include-untradeable
./.venv/bin/python scripts/live_capable_report.py --top 8
```

### 3. The candidate is structurally decent

The candidate should not only be tradeable, but also reasonably attractive.

Required:

- edge is positive or near-positive
- confidence is not weak
- execution quality is not weak
- spread is acceptable
- no obvious orderbook anomalies

### 4. Live risk rails pass

All risk checks must remain green before preview and before submit.

Required:

- kill switch is off
- minimum balance check passes
- daily loss cap check passes
- total exposure cap check passes
- per-ticker exposure cap check passes
- open-order cap check passes

Recommended commands:

```bash
./.venv/bin/python scripts/live_kill_switch.py --with-account
./.venv/bin/python scripts/live_readiness_check.py
```

### 5. The live allowlist is pinned to one ticker

The first live order must be constrained to exactly one market.

Required in `.env`:

```env
LIVE_ORDER_ALLOWLIST_TICKER=YOUR-EXACT-TICKER
```

### 6. Submission is disabled for the preview step

Required in `.env` before preview:

```env
LIVE_ORDER_SUBMIT_ENABLED=false
```

## Preview Step

Run readiness and preview before any submit.

```bash
./.venv/bin/python scripts/live_order_readiness_check.py --ticker YOUR-TICKER --side yes --price YOUR-PRICE --max-cost 1000
./.venv/bin/python scripts/live_small_order.py --ticker YOUR-TICKER --side yes --price YOUR-PRICE --max-cost 1000
```

Required:

- readiness allows preview
- orderbook tradeability is true
- ticker matches the allowlist
- price matches the current book closely enough
- max cost is correctly capped
- payload looks correct

If any of these fail, stop and do not submit.

## Submission Step

Only after preview passes:

1. enable submit in `.env`

```env
LIVE_ORDER_SUBMIT_ENABLED=true
```

2. submit exactly one tiny order

```bash
./.venv/bin/python scripts/live_small_order.py --ticker YOUR-TICKER --side yes --price YOUR-PRICE --max-cost 1000 --submit
```

Rules for the first live order:

- exactly one ticker
- exactly one tiny order
- no autonomous follow-up execution
- manual review after the result

## Immediate Post-Trade Checks

After submit, refresh and verify the full tracking path.

```bash
./.venv/bin/python scripts/demo_sync.py
./.venv/bin/python scripts/refresh_positions.py
./.venv/bin/python scripts/signal_outcomes.py --limit 50
```

Required:

- order was accepted or rejected cleanly
- any fill is recorded
- position ledger updated correctly
- signal lineage is preserved
- no unexpected exposure appears

## Stop Conditions

Do not continue beyond one tiny live order if any of the following happen:

- readiness check is ambiguous
- tradeability flips away before submit
- payload does not match expectation
- order result is unclear
- ledgers fail to reconcile
- position state looks inconsistent
- kill switch or risk state changes unexpectedly

## Definition Of Success

The first live order is considered a success only if all of the following are true:

- the order path worked as expected
- the result was observable end-to-end
- local ledgers match venue state
- risk rails remained intact
- we can explain the outcome clearly

Only after that do we consider a second live test.
