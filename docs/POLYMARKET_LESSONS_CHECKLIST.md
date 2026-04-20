# Polymarket Lessons Checklist For Kalshi

This checklist captures the main operational and architectural lessons from the Polymarket bot work so we do not repeat the same mistakes while building the Kalshi bot.

The point is not to copy venue-specific code. The point is to preserve the hard-earned lessons about live safety, state correctness, executability, analytics, and rollout discipline.

## Core Rule

Before we optimize for profit, we must first prove:

- mode isolation is real
- state is trustworthy
- execution assumptions are honest
- failures are observable

If any of those are weak, adding more strategy logic usually makes the bot more dangerous, not more profitable.

## Phase 0: Non-Negotiables

These must stay true throughout the project:

- no undocumented or ambiguous execution modes
- no shared live and test artifacts
- no blind retries on structurally bad setups
- no threshold loosening without evidence that the blocker is not market structure
- no autonomous live trading without an observe and assisted path first

## Phase 1: Must-Have Before Paper

### Mode Isolation

- [ ] `observe`, `paper`, and `live` are separate and explicit modes
- [ ] startup logs clearly print current mode
- [ ] execution-disabled modes print an unambiguous banner
- [ ] no order submission path can run in `observe`
- [ ] no real venue order submission path can run in `paper`

### Data And Artifact Isolation

- [ ] separate data/state/report paths for `observe`, `paper`, `live`, and tests
- [ ] tests cannot overwrite paper or live artifacts
- [ ] report builders follow the active ledger/state path, not a stale import-time path
- [ ] local ledgers and reports always record their source path

### State Correctness

- [ ] paper positions are persisted and reload cleanly after restart
- [ ] entries and closes keep full signal context
- [ ] every close preserves enough metadata for later analysis
- [ ] local state can be rebuilt from ledger artifacts if needed

### Rejection Visibility

- [ ] every skipped candidate has a structured reason
- [ ] rejection reasons are grouped and inspectable
- [ ] repeated skips can be analyzed by reason, market, and context

## Phase 2: Must-Have Before Live Observe

### Authoritative Venue State

- [ ] balances come from Kalshi-authoritative sources
- [ ] orders come from Kalshi-authoritative sources
- [ ] positions come from Kalshi-authoritative sources
- [ ] local cache is treated as a performance layer, not truth
- [ ] periodic authoritative reconcile exists even when stream/cache looks healthy

### Observe-Only Honesty

- [ ] observe startup proves execution is disabled in logs
- [ ] live preflight can run without silently enabling order submission
- [ ] observe mode can be interrupted/restarted without corrupting state
- [ ] observe artifacts are mode-scoped and safe to inspect later

### Market Data Integrity

- [ ] market reads distinguish between interesting and executable markets
- [ ] orderbook availability is tracked explicitly
- [ ] spread and size are measured before any live-entry design is trusted
- [ ] stale or missing book states are visible in logs and reports

### Failure Visibility

- [ ] websocket health is surfaced
- [ ] reconcile mismatches are surfaced
- [ ] auth/preflight failures are surfaced clearly
- [ ] repeated dead opportunities are easy to identify

## Phase 3: Must-Have Before Assisted Live

### Executability First

- [ ] candidate ranking includes executable quality, not just theoretical edge
- [ ] the bot can explain why a candidate is not tradable
- [ ] repeated dead-book or dead-market setups get cooled down
- [ ] watchlist churn does not masquerade as a trade signal problem

### Risk Rails

- [ ] hard max order size
- [ ] hard max exposure per ticker
- [ ] hard max open positions
- [ ] hard daily loss stop
- [ ] kill switch for new entries
- [ ] duplicate order suppression

### Ledger Quality

- [ ] every live or assisted action is attributable to a specific signal
- [ ] signal metadata is preserved into close events
- [ ] order, fill, and position state can be reconciled back to one another
- [ ] paper and live feedback loops read from clean, trustworthy ledgers

## Phase 4: Must-Have Before Autonomous Live

### Execution Discipline

- [ ] entry policy is separated from execution policy
- [ ] exit policy is separated from entry policy
- [ ] thin-book handling is explicit
- [ ] exit urgency is explicit
- [ ] deferred or hybrid exit behavior is logged and reviewable

### Operational Safety

- [ ] auto-disable triggers exist for repeated venue or reconcile failures
- [ ] stream disconnect tolerance is defined
- [ ] unexpected open-position count halts new entries
- [ ] risk manager can stop the bot from adding exposure even if signals keep arriving

### Analytics

- [ ] full funnel report exists:
- [ ] found
- [ ] ranked
- [ ] filtered
- [ ] non-executable
- [ ] duplicate
- [ ] cooldowned
- [ ] traded
- [ ] profitable
- [ ] losing

### Learning Loop

- [ ] realized performance is tied back to signal labels
- [ ] poor buckets can be identified by context
- [ ] improvements are based on real outcomes, not intuition alone

## Polymarket Mistakes We Should Not Repeat

### 1. Fake Observe-Only Behavior

What went wrong:

- a flag looked like observe-only but did not actually disable execution

Guardrail:

- every safe mode must prove itself in startup logs and code path separation

### 2. Stale Local Position State

What went wrong:

- manual closes or missing stream updates left local position state wrong

Guardrail:

- authoritative reconcile must exist even when local state looks healthy

### 3. Test Data Poisoning Live Reports

What went wrong:

- a live performance artifact pointed at a temp test ledger

Guardrail:

- all report builders and state paths must be mode-aware and ledger-relative

### 4. Repeatedly Retrying Dead Opportunities

What went wrong:

- structurally dead setups kept resurfacing

Guardrail:

- repeated dead setups need cooldowns backed by history

### 5. Mistaking Market Structure Problems For Threshold Problems

What went wrong:

- it was tempting to loosen filters when the real blocker was no book or bad execution quality

Guardrail:

- never tune thresholds until rejection analytics prove the blocker is not market structure

### 6. Weak Ledger Context

What went wrong:

- closes lost the thesis/signal labels needed for useful analysis

Guardrail:

- preserve full signal context from open to close from day one

## Current Kalshi Gating Questions

Before each new phase, we should be able to answer:

### Before Paper

- [ ] Can we prove mode isolation?
- [ ] Can we trust the local ledger after restart?
- [ ] Can we explain every skip?

### Before Live Observe

- [ ] Can we prove execution is disabled?
- [ ] Can we distinguish stale/no-book conditions from real signals?
- [ ] Can we trust venue state more than local cache?

### Before Assisted Live

- [ ] Can we identify truly tradable candidates?
- [ ] Can we cap loss and exposure hard in code?
- [ ] Can we reconcile every order and position cleanly?

### Before Autonomous Live

- [ ] Can we stop the bot quickly and safely?
- [ ] Can we diagnose why a trade was taken, skipped, or exited?
- [ ] Can we prove positive behavior on a small real sample first?

## Recommended Use

Use this file as a gating checklist, not a wish list.

The right pattern is:

1. choose the next live-readiness phase
2. mark the required checklist items
3. implement only what is needed for that phase
4. validate in the safest possible mode
5. only then move to the next phase

## Immediate Recommendation

For the Kalshi bot right now, the next most important checks are:

- [ ] confirm true mode and data-path isolation across observe, paper, live, and tests
- [ ] confirm authoritative state and reconcile design before live automation
- [ ] add structured rejection analytics before deeper strategy tuning
- [ ] keep live work in observe or assisted mode until executability is measured honestly
