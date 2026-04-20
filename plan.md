# Kalshi Bot Build Plan

This document is the phase-by-phase implementation plan for the Kalshi bot.

It is intentionally shaped by the Polymarket bot lessons:
- mode isolation must be real, not assumed
- observe-only validation must happen after every live-affecting change
- authoritative venue state must beat local cache
- executability and market structure matter as much as signal quality
- rejection analytics are required early
- dead opportunities must be cooled down instead of retried forever
- thesis/context must survive the full trade lifecycle
- training and profitability tuning come after trustworthy live and paper data exists

## Global Rule

We do not advance to the next phase until the current phase has passed observe-only validation.

Supported observe-only command:

```bash
./venv/bin/python main.py --live --observe-only
```

For the Kalshi repo, the equivalent observe-only path must remain explicit, documented, and provably non-executing. If a validation run leaves any ambiguity about whether execution is disabled, we stop and fix that before moving on.

## Phase 1: Mode And State Foundations

### Goal

Make the bot structurally safe before making it smart.

### Build

- implement explicit `observe`, `paper`, and `live` modes
- ensure startup banners clearly show mode and execution status
- hard-block all execution paths in observe mode
- isolate file paths for:
  - observe artifacts
  - paper artifacts
  - live artifacts
  - test artifacts
- make report and ledger paths resolve from active mode and active data directory
- make restart and state reload deterministic

### Polymarket Lessons Applied

- fake observe-only behavior is dangerous
- test artifacts must never overwrite live artifacts
- state paths must not depend on stale config resolved at import time

### Deliverables

- mode router
- mode-specific path resolver
- observe-safe startup checks
- restart-safe state loader

### Acceptance Criteria

- observe mode can never submit orders
- paper and live do not share state or report files
- logs explicitly prove when execution is disabled
- restart preserves only the correct mode-scoped state

### Observe-Only Signoff

- start the bot in observe mode
- verify logs explicitly show execution disabled
- verify no live submission code path is reachable
- verify only observe-scoped files are written
- restart and confirm state reload is clean

## Phase 2: Authoritative Venue State

### Goal

Make Kalshi venue truth stronger than local assumptions.

### Build

- authoritative balance fetch
- authoritative open orders fetch
- authoritative positions and fills fetch
- stream-backed cache where supported
- scheduled authoritative reconcile loop
- mismatch detection and repair of local state
- clear logging for drift and repair

### Polymarket Lessons Applied

- streams and caches drift
- manual intervention and partial updates happen
- healthy-looking state is not the same as correct state

### Deliverables

- reconcile service
- venue-state snapshot model
- mismatch detector
- repair path

### Acceptance Criteria

- local cache can be rebuilt from venue truth
- stale local state is detected and corrected
- reconnects and restarts do not leave orphaned state

### Observe-Only Signoff

- run observe mode with full auth enabled
- verify balance, order, and position state refreshes correctly
- simulate stale local state and confirm reconcile repairs it
- verify logs clearly show mismatch detection and repair actions

## Phase 3: Executability And Market Integrity

### Goal

Separate interesting research candidates from actually tradable candidates.

### Build

- orderbook presence checks
- top-of-book depth checks
- spread and price sanity checks
- minimum executable size checks
- small-size exit feasibility estimate
- executable score distinct from research score
- structured reasons for non-tradeability

### Polymarket Lessons Applied

- market structure killed more trades than weak thesis
- many “good” signals were dead because there was no usable book
- threshold tuning is pointless if the real blocker is non-executability

### Deliverables

- executability scorer
- market integrity gate
- non-tradeability reason taxonomy

### Acceptance Criteria

- every candidate can be explained as tradable or not tradable
- research score and executable score are both visible
- spread, depth, and size checks are included in decisions

### Observe-Only Signoff

- run observe mode over multiple cycles
- verify each candidate shows:
  - theoretical attractiveness
  - executable attractiveness
  - explicit rejection reason if blocked
- confirm dead-book or wide-book markets are identified honestly

## Phase 4: Rejection Analytics And Dead-Market Suppression

### Goal

Learn from failed candidates instead of revisiting them blindly.

### Build

- structured rejection event log
- aggregate rejection report
- near-miss report
- repeated dead-market cooldowns
- grouping by strategy, context, market type, and rejection reason
- historical suppression for structurally dead candidates

### Polymarket Lessons Applied

- without rejection analytics, we guessed wrong
- repeated dead opportunities waste scan budget and operator attention
- cooldowns for structurally dead setups are a practical profit improvement

### Deliverables

- rejection event store
- aggregate funnel report
- cooldown state
- near-miss analytics

### Acceptance Criteria

- every rejected candidate has a structured reason
- repeated dead candidates are cooled down
- top rejection bottlenecks can be identified from data, not intuition

### Observe-Only Signoff

- run a longer observe soak
- verify rejection reports update correctly
- verify repeated dead candidates get suppressed
- confirm logs remain readable and diagnosable

## Phase 5: Paper Trading With Thesis-Rich Ledger

### Goal

Prove the full lifecycle before real money is involved.

### Build

- paper entry and exit lifecycle
- thesis-rich trade ledger
- position journal
- full signal context captured at open
- full signal context preserved at close
- report builder from paper ledger

### Polymarket Lessons Applied

- later tuning is only as good as the ledger
- closes that lose context make profitability analysis much weaker
- lifecycle persistence must be designed early, not patched later

### Deliverables

- paper execution engine
- thesis-rich ledger schema
- paper performance report

### Acceptance Criteria

- paper entries persist correctly
- paper closes preserve thesis/context
- restart does not lose paper state
- reports rebuild from paper ledger only

### Observe-Only Signoff

- validate any live-affecting code in observe mode first
- then run paper mode separately
- confirm no observe files are polluted by paper runs
- confirm paper reports and state rebuild cleanly after restart

## Phase 6: Live Risk Manager

### Goal

Add non-negotiable live protection before any serious live automation.

### Build

- max daily loss cap
- max open positions
- max total exposure
- max per-market exposure
- max order notional
- order-rate protection
- kill switch
- emergency disable path
- live risk state persistence

### Polymarket Lessons Applied

- safety must live in code, not just in operator discipline
- conservative caps prevent small mistakes from compounding
- kill switches must be explicit and testable

### Deliverables

- live risk manager
- live risk config
- kill switch mechanism
- risk-state persistence

### Acceptance Criteria

- live entries are blocked when limits are breached
- kill switch halts new entries immediately
- risk state survives restart
- logs explain risk blocks clearly

### Observe-Only Signoff

- run observe mode with risk manager enabled
- simulate limit breaches and confirm entries are blocked
- trigger kill switch and verify no new execution path is available
- confirm logs show precise block reasons

## Phase 7: Assisted Live Queue

### Goal

Introduce human-in-the-loop live trading before autonomous live.

### Build

- assisted-live candidate queue
- operator review summary for each candidate
- executable summary
- risk summary
- approve or reject workflow
- audit trail of human decisions
- immediate reconcile after approved action

### Polymarket Lessons Applied

- do not jump from observe to autonomous live
- real venue behavior must be validated on small, intentional actions
- operator review is valuable while execution assumptions are still maturing

### Deliverables

- assisted-live queue
- approval interface or CLI flow
- decision audit log

### Acceptance Criteria

- candidates can be reviewed safely before live action
- approved actions reconcile cleanly
- rejected actions are logged with reasons
- execution remains hard-capped and narrow

### Observe-Only Signoff

- run the full assisted pipeline in observe mode
- confirm proposals appear without any real order path
- verify logs clearly distinguish “candidate”, “approved”, and “blocked”
- confirm risk manager still gates everything underneath

## Phase 8: Narrow Autonomous Live

### Goal

Allow small autonomous live trading only in a narrow, controlled slice.

### Build

- one strategy family only
- one or a few allowed market classes only
- tiny max notional
- anomaly-triggered automatic disable
- full live funnel analytics
- live order and fill reconciliation
- exit handling with conservative defaults

### Polymarket Lessons Applied

- autonomy should come after observability
- narrow scope is safer than broad autonomy
- unclear behavior in live mode is unacceptable

### Deliverables

- narrow autonomous live policy
- anomaly detector
- auto-disable path
- live funnel reporting

### Acceptance Criteria

- autonomous live is restricted to a small and explicit slice
- anomalies halt new entries automatically
- live actions reconcile cleanly and predictably
- every live action is visible in reports

### Observe-Only Signoff

- validate every autonomy rule change in observe mode before enabling it live
- confirm disable paths, caps, and candidate gating remain unambiguous
- compare candidate funnel in observe mode against autonomous rules

## Phase 9: Profitability Optimization And Training

### Goal

Improve profitability only after the data and lifecycle are trustworthy.

### Build

- full funnel performance reports
- bucketed profitability analysis
- executability-aware ranking refinements
- dead-market suppression tuning
- context-specific policy tuning
- narrow decision models trained on trustworthy historical and live-labeled data

Recommended decision models:
- attempt-entry model
- executability model
- exit-mode helper
- regime suppression model

### Polymarket Lessons Applied

- do not loosen thresholds just because the bot is inactive
- if the blocker is market structure, more permissive settings will usually make results worse
- train narrow decision layers, not one black-box buy or sell model

### Deliverables

- profitability dashboards or reports
- labeled training dataset builder
- offline evaluation pipeline
- safe live inference hook that only nudges ranking or thresholds

### Acceptance Criteria

- profitability improvements are explainable
- tuned behavior can be traced to evidence
- hard safety guards remain unchanged
- model-assisted changes are advisory or softly bounded at first

### Observe-Only Signoff

- every tuning change runs in observe mode first
- compare before and after on:
  - candidate count
  - rejection reasons
  - executable shortlist quality
  - dead-market retry rate
  - ranking stability

## Recommended Implementation Order

1. Phase 1: Mode And State Foundations
2. Phase 2: Authoritative Venue State
3. Phase 3: Executability And Market Integrity
4. Phase 4: Rejection Analytics And Dead-Market Suppression
5. Phase 5: Paper Trading With Thesis-Rich Ledger
6. Phase 6: Live Risk Manager
7. Phase 7: Assisted Live Queue
8. Phase 8: Narrow Autonomous Live
9. Phase 9: Profitability Optimization And Training

## Non-Negotiable Rules

- never skip observe-only validation for a live-affecting change
- never trust local state over venue truth without reconcile
- never share test, paper, and live report paths
- never let a close event lose its thesis context
- never tune thresholds before confirming the real bottleneck
- never scale autonomy faster than observability

## Definition Of Success

This plan succeeds if the Kalshi bot becomes:
- operationally safe
- observably correct
- honest about executability
- resistant to stale state and dead-market loops
- capable of small real trading before broad autonomy
- able to improve profitability from trustworthy data instead of guesswork
