# Live Readiness Plan

This plan is designed to get the Kalshi bot to a genuinely live-ready state as fast as possible without pretending we can remove risk. We cannot guarantee profits or guarantee zero losses. What we can do is structure the rollout so the bot only earns the right to scale after it proves three things:

- it can execute safely
- it can find real, executable edge
- it can survive mistakes without damaging the account

## Bottom Line

The shortest safe path is:

1. harden execution and risk rails
2. improve executable-opportunity selection
3. run tiny live manual tests
4. run tiny live assisted trading
5. only then enable narrow autonomous live trading

The current repo is strong on:

- market observation
- candidate scoring
- alerting and summaries
- paper simulation
- manual order preview

The current repo is still weak on:

- executable market selection
- live entry/exit coordination
- position sizing and account-level risk controls
- autonomous live lifecycle management
- post-trade analytics tied back to signal quality

## Non-Negotiables

Before any autonomous live trading:

- every live order path must be hard-capped in code
- every live order must be attributable to one signal record
- every live order must reconcile into local position state
- the bot must tolerate disconnects and partial failures cleanly
- there must be a kill switch that halts new entries immediately

Before any capital increase:

- the bot must show positive expectancy in tiny live tests
- fills must behave roughly as assumed by the strategy
- slippage and fees must be measured from real executions, not guesses

## Phase 1: Execution Safety

Goal: make it hard to lose money due to plumbing mistakes.

Build:

- strict live mode separation from observe and paper
- one-entry-at-a-time live executor
- max daily loss guard
- max open positions guard
- max exposure per ticker
- max total exposure
- max order count per hour
- kill switch file/env flag
- duplicate-order suppression using stable client IDs
- mandatory post-submit reconcile and position refresh

Done when:

- no order can submit without passing preflight
- no order can submit above configured caps
- no order can submit outside allowlist when allowlist is set
- every order is logged, reconciled, and visible in local ledgers

## Phase 2: Executable Opportunity Engine

Goal: stop picking interesting markets and start picking tradable markets.

Build:

- execution-quality filter on top of research candidates
- require non-empty orderbook for live candidates
- require minimum quoted size near target price
- require maximum spread threshold
- require entry and exit feasibility for small size
- rank by executable edge, not only theoretical edge
- separate watchlist score from executable score

Done when:

- the bot can output a shortlist of markets that are both attractive and realistically tradable
- each candidate has:
  - theoretical edge
  - executable edge
  - expected slippage
  - estimated exit difficulty

## Phase 3: Signal Validation

Goal: prove the signals are not just noise.

Build:

- signal journal linking every live/paper decision to:
  - candidate snapshot
  - edge
  - confidence
  - trend score
  - orderbook context
- replay and review scripts for:
  - winning trades
  - losing trades
  - missed trades
- bucket performance by:
  - edge range
  - confidence range
  - spread regime
  - volume regime
  - time-to-resolution

Done when:

- we can answer which signal buckets actually make money
- we can stop trading bad buckets quickly

## Phase 4: Tiny Live Manual Tests

Goal: verify the exchange interaction with real money before automation.

Process:

- use only hard-capped manual live orders
- one ticker allowlisted at a time
- one tiny entry at a time
- reconcile immediately after each order
- log actual fill, fees, and exit path

Success criteria:

- order payloads are accepted cleanly
- fill behavior matches expectations closely enough
- cancel and reconciliation flows behave correctly
- no orphaned or confusing position state

Done when:

- we have a small but clean sample of real live orders
- we trust the plumbing more than we trust our assumptions

## Phase 5: Tiny Live Assisted Trading

Goal: keep the human in the loop while letting the bot do the heavy lifting.

Build:

- bot proposes only high-conviction executable candidates
- human approves each entry
- bot handles post-entry monitoring, alerting, and exit suggestions
- optional auto-exit only for pre-approved stop/profit rules

Success criteria:

- entries are high-quality and operationally smooth
- exits are understandable and consistent
- strategy metrics remain positive after fees/slippage

## Phase 6: Narrow Autonomous Live Trading

Goal: let the bot trade a very small, very controlled slice automatically.

Scope:

- one strategy family only
- one or a few market types only
- tiny max notional
- tight exposure and loss caps
- auto-disable on any anomaly

Auto-disable triggers:

- repeated order rejects
- reconciliation mismatch
- websocket disconnect beyond tolerance
- unexpected open position count
- daily loss threshold hit
- spread/liquidity falling outside safe band

Done when:

- the bot can run for days with clean state
- no unexplained orders or positions occur
- expectancy remains positive on real fills

## Phase 7: Scale Rules

Goal: scale only after live data proves we should.

Rules:

- do not scale because the bot “looks good”
- scale only after enough live trades in one narrow regime
- increase only one variable at a time:
  - size
  - number of concurrent positions
  - market coverage

Example scale ladder:

- stage 1: $10 max order cost, 1 open position
- stage 2: $10 max order cost, 2 open positions
- stage 3: $25 max order cost, 2 open positions
- stage 4: broader market set only if prior stage remains healthy

## What To Build Next

Priority order:

1. execution-quality selector for truly tradable candidates
2. live risk manager with kill switch, daily loss cap, max exposure
3. signal journal tying orders back to alerts/candidates
4. assisted live queue for one-by-one approval
5. autonomous entry gate for one narrow strategy

## Immediate 3-Step Sprint

If the objective is to move fast without being reckless, the next sprint should be:

1. Build executable-candidate scoring
   Output a shortlist that requires:
   - non-empty book
   - reasonable spread
   - enough size near our price
   - small-order exit feasibility

2. Build live risk manager
   Add:
   - daily loss stop
   - max open positions
   - max per-ticker exposure
   - kill switch
   - forced halt on reconciliation mismatch

3. Build assisted live trade queue
   Let the bot:
   - propose one best tradable setup
   - show rationale and risk
   - wait for explicit approval
   - reconcile and monitor automatically afterward

## Operator Commands We Should End Up With

- `python scripts/live_readiness_check.py`
- `python scripts/live_order_readiness_check.py --ticker ...`
- `python scripts/live_small_order.py --ticker ... --yes-price ...`
- `python scripts/observe_summary.py --high-conviction-only`
- `python scripts/assist_live_queue.py`
- `python scripts/live_kill_switch.py --enable`
- `python scripts/live_kill_switch.py --disable`

## Recommendation

Do not jump straight from observe mode to autonomous live trading.

The fastest realistic path to making money is:

- improve candidate executability
- run tiny live assisted trades
- measure real fill quality
- promote only proven setups into automation

That is slower than flipping a switch, but much faster than blowing confidence or capital on a bad first live rollout.
