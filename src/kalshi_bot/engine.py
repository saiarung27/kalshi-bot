from __future__ import annotations

import time
from datetime import datetime, timezone
from dataclasses import dataclass
import asyncio

import httpx

from kalshi_bot.clients.rest import KalshiRestClient
from kalshi_bot.clients.websocket import KalshiWebSocketClient
from kalshi_bot.config import settings
from kalshi_bot.live_assist import execution_history_gate
from kalshi_bot.logger import log
from kalshi_bot.models import MarketSnapshot, PaperTrade, ResearchCandidate
from kalshi_bot.observe_memory import ObserveLiquidityMemory, summarize_memory_entry
from kalshi_bot.orderbook import summarize_orderbook
from kalshi_bot.paper import PaperPortfolio
from kalshi_bot.strategies.research import ResearchScreenStrategy
from kalshi_bot.utils.persistence import append_jsonl


@dataclass(slots=True)
class ObserveResult:
    cycle: int
    scanned_count: int
    candidate_count: int
    warm_count: int
    quoted_count: int
    duration_seconds: float
    top_candidates: list[ResearchCandidate]


@dataclass(slots=True)
class ObserveDelta:
    new_candidates: list[ResearchCandidate]
    dropped_candidates: list[ResearchCandidate]
    improving_candidates: list[tuple[ResearchCandidate, float]]
    deteriorating_candidates: list[tuple[ResearchCandidate, float]]
    strongest_edge: ResearchCandidate | None
    strongest_confidence: ResearchCandidate | None


@dataclass(slots=True)
class ObserveAlert:
    cycle: int
    ticker: str
    reasons: list[str]
    trend_score: float
    candidate: ResearchCandidate


@dataclass(slots=True)
class PromotionWatchAlert:
    cycle: int
    ticker: str
    blockers: list[str]
    candidate: ResearchCandidate
    execution_history: dict[str, object]


@dataclass(slots=True)
class PaperResult:
    cycle: int
    scanned_count: int
    candidate_count: int
    opened_trades: list[PaperTrade]
    closed_trades: list[PaperTrade]
    cash: float
    equity: float
    open_positions: int
    active_cooldowns: int
    duration_seconds: float


class KalshiResearchEngine:
    def __init__(self) -> None:
        self.client = KalshiRestClient()
        self.ws_client = KalshiWebSocketClient()
        self.strategy = ResearchScreenStrategy()
        self.paper_portfolio = PaperPortfolio()
        self.observe_memory = ObserveLiquidityMemory()
        self._previous_observe_candidates: dict[str, ResearchCandidate] = {}
        self._active_observe_alerts: set[str] = set()
        self._active_promotion_alerts: set[str] = set()

    def scan(self, *, limit: int | None = None) -> list[MarketSnapshot]:
        markets = self.client.get_markets(limit=limit or settings.research_market_limit)
        snapshots: list[MarketSnapshot] = []

        for market in markets:
            snapshots.append(
                MarketSnapshot(
                    market_ticker=str(market.get("ticker") or ""),
                    title=str(market.get("title") or market.get("subtitle") or ""),
                    subtitle=str(
                        market.get("subtitle")
                        or market.get("yes_sub_title")
                        or market.get("no_sub_title")
                        or ""
                    ),
                    status=str(market.get("status") or ""),
                    last_price=_safe_float(
                        market.get("last_price")
                        or market.get("last_price_dollars")
                        or market.get("yes_price")
                    ),
                    yes_bid=_safe_float(market.get("yes_bid") or market.get("yes_bid_dollars")),
                    yes_ask=_safe_float(market.get("yes_ask") or market.get("yes_ask_dollars")),
                    volume=_safe_float(market.get("volume") or market.get("volume_fp") or market.get("volume_24h_fp")),
                    open_interest=_safe_float(market.get("open_interest") or market.get("open_interest_fp")),
                    close_time=str(market.get("close_time") or market.get("expiration_time") or ""),
                    raw_market=market,
                )
            )
        return snapshots

    def scan_for_observe(self) -> list[MarketSnapshot]:
        seed_limit = max(settings.observe_seed_market_limit, settings.observe_tracked_market_limit)
        snapshots = self.scan(limit=seed_limit)
        return self._select_observe_markets(snapshots)

    def find_opportunities(self, snapshots: list[MarketSnapshot]) -> list[ResearchCandidate]:
        return self.strategy.find(snapshots)

    def observe(self, *, max_cycles: int | None = None, poll_seconds: float | None = None) -> None:
        if settings.observe_use_streams and self.client.is_authenticated():
            self.observe_stream(max_cycles=max_cycles)
            return

        max_cycles = settings.observe_max_cycles if max_cycles is None else max_cycles
        poll_seconds = settings.observe_poll_seconds if poll_seconds is None else poll_seconds

        cycle = 0
        while True:
            cycle += 1
            started_at = time.time()
            try:
                self._run_observe_cycle(cycle=cycle, snapshots=self.scan_for_observe())
            except httpx.HTTPStatusError as exc:
                self._print_http_error(exc)
                break
            except httpx.HTTPError as exc:
                print(f"[observe] cycle={cycle} transport_error={exc}")
            except KeyboardInterrupt:
                print("\n[observe] stopped by user")
                break

            if max_cycles > 0 and cycle >= max_cycles:
                break
            time.sleep(max(1.0, poll_seconds))

    def observe_stream(self, *, max_cycles: int | None = None) -> None:
        asyncio.run(self._observe_stream(max_cycles=max_cycles))

    async def _observe_stream(self, *, max_cycles: int | None = None) -> None:
        max_cycles = settings.observe_max_cycles if max_cycles is None else max_cycles
        cycle = 0
        last_run_at = 0.0
        last_reseed_at = time.time()
        market_map, tracked_tickers = self._reseed_observe_markets(previous_market_map=None)
        started = False
        try:
            if tracked_tickers:
                cycle += 1
                self._run_observe_cycle(cycle=cycle, snapshots=list(market_map.values()))
                last_run_at = time.time()
                last_reseed_at = last_run_at
                started = True
                if max_cycles > 0 and cycle >= max_cycles:
                    return

            while True:
                stream = self.ws_client.stream_tickers(tracked_tickers)
                try:
                    while True:
                        reseed_remaining = max(0.1, settings.observe_reseed_seconds - (time.time() - last_reseed_at))
                        wait_timeout = min(
                            max(0.1, settings.observe_stream_flush_seconds),
                            reseed_remaining,
                        )
                        try:
                            message = await asyncio.wait_for(stream.__anext__(), timeout=wait_timeout)
                        except asyncio.TimeoutError:
                            now = time.time()
                            if (now - last_reseed_at) >= settings.observe_reseed_seconds:
                                market_map, tracked_tickers = self._reseed_observe_markets(
                                    previous_market_map=market_map,
                                )
                                last_reseed_at = now
                                break
                            continue
                        except StopAsyncIteration:
                            break

                        message_type = str(message.get("type") or "")
                        if message_type == "ticker":
                            self._apply_ticker_update(
                                market_map,
                                message.get("msg") or {},
                                mode="observe",
                                verbose=settings.observe_verbose_logs,
                            )
                        elif message_type not in {"subscribed", "ok"}:
                            print(f"[observe][stream] ws_message type={message_type}")

                        now = time.time()
                        if (now - last_reseed_at) >= settings.observe_reseed_seconds:
                            market_map, tracked_tickers = self._reseed_observe_markets(
                                previous_market_map=market_map,
                            )
                            last_reseed_at = now
                            break
                        if (now - last_run_at) < max(0.1, settings.observe_stream_flush_seconds):
                            continue

                        cycle += 1
                        self._run_observe_cycle(cycle=cycle, snapshots=list(market_map.values()))
                        last_run_at = now
                        started = True
                        if max_cycles > 0 and cycle >= max_cycles:
                            return
                finally:
                    await stream.aclose()

                if not tracked_tickers and not started:
                    break
        except RuntimeError as exc:
            print(f"[observe][stream] disabled reason={exc}")
            print("[observe][stream] falling back to polling mode")
            log.warning("Observe stream disabled: %s", exc)
            log.info("Observe stream falling back to polling mode")
            self.observe(max_cycles=max_cycles, poll_seconds=settings.observe_poll_seconds)

    def paper_trade(self, *, max_cycles: int | None = None, poll_seconds: float | None = None) -> None:
        if settings.paper_use_streams and self.client.is_authenticated():
            self.paper_trade_stream(max_cycles=max_cycles)
            return

        max_cycles = settings.paper_max_cycles if max_cycles is None else max_cycles
        poll_seconds = settings.paper_poll_seconds if poll_seconds is None else poll_seconds

        cycle = 0
        while True:
            cycle += 1
            try:
                self._run_paper_cycle(cycle=cycle, snapshots=self.scan())
            except httpx.HTTPStatusError as exc:
                self._print_http_error(exc, mode="paper")
                break
            except httpx.HTTPError as exc:
                print(f"[paper] cycle={cycle} transport_error={exc}")
            except KeyboardInterrupt:
                print("\n[paper] stopped by user")
                break

            if max_cycles > 0 and cycle >= max_cycles:
                break
            time.sleep(max(1.0, poll_seconds))

    def paper_trade_stream(self, *, max_cycles: int | None = None) -> None:
        asyncio.run(self._paper_trade_stream(max_cycles=max_cycles))

    async def _paper_trade_stream(self, *, max_cycles: int | None = None) -> None:
        max_cycles = settings.paper_max_cycles if max_cycles is None else max_cycles
        snapshots = self.scan()
        market_map = {market.market_ticker: market for market in snapshots}
        tracked_tickers = [market.market_ticker for market in snapshots if market.market_ticker]
        cycle = 0
        last_run_at = 0.0

        print(
            f"[paper][stream] enabled=true tracked_markets={len(tracked_tickers)} "
            f"flush={settings.paper_stream_flush_seconds:.2f}s"
        )
        log.info(
            "Paper stream enabled | tracked_markets=%s flush=%.2fs",
            len(tracked_tickers),
            settings.paper_stream_flush_seconds,
        )

        # Run one baseline cycle before waiting for updates.
        cycle += 1
        self._run_paper_cycle(cycle=cycle, snapshots=list(market_map.values()))
        last_run_at = time.time()
        if max_cycles > 0 and cycle >= max_cycles:
            return

        try:
            async for message in self.ws_client.stream_tickers(tracked_tickers):
                message_type = str(message.get("type") or "")
                if message_type == "ticker":
                    self._apply_ticker_update(
                        market_map,
                        message.get("msg") or {},
                        mode="paper",
                        verbose=settings.paper_verbose_logs,
                    )
                elif settings.paper_verbose_logs and message_type not in {"subscribed", "ok"}:
                    print(f"[paper][stream] ws_message type={message_type}")

                if (time.time() - last_run_at) < max(0.1, settings.paper_stream_flush_seconds):
                    continue

                cycle += 1
                self._run_paper_cycle(cycle=cycle, snapshots=list(market_map.values()))
                last_run_at = time.time()
                if max_cycles > 0 and cycle >= max_cycles:
                    break
        except RuntimeError as exc:
            print(f"[paper][stream] disabled reason={exc}")
            print("[paper][stream] falling back to polling mode")
            log.warning("Paper stream disabled: %s", exc)
            log.info("Paper stream falling back to polling mode")
            self.paper_trade(max_cycles=max_cycles, poll_seconds=settings.paper_poll_seconds)

    def shutdown(self) -> None:
        self.client.close()

    def _run_observe_cycle(self, *, cycle: int, snapshots: list[MarketSnapshot]) -> None:
        started_at = time.time()
        opportunities, diagnostics = self.strategy.analyze(
            snapshots,
            allow_ask_only=settings.observe_allow_ask_only_signals,
        )
        snapshots, opportunities, diagnostics = self._enrich_observe_candidates_with_orderbooks(
            snapshots=snapshots,
            opportunities=opportunities,
        )
        delta = self._build_observe_delta(opportunities)
        warm_count = sum(1 for market in snapshots if market.last_price > 0 or market.yes_ask > 0 or market.yes_bid > 0)
        quoted_count = sum(1 for market in snapshots if market.yes_bid > 0 and market.yes_ask > 0)
        result = ObserveResult(
            cycle=cycle,
            scanned_count=len(snapshots),
            candidate_count=len(opportunities),
            warm_count=warm_count,
            quoted_count=quoted_count,
            duration_seconds=time.time() - started_at,
            top_candidates=opportunities[:5],
        )
        if settings.observe_verbose_logs:
            self._print_observe_verbose_cycle(
                cycle=cycle,
                snapshots=snapshots,
                opportunities=opportunities,
                diagnostics=diagnostics,
                delta=delta,
            )
        self._record_observe_result(result)
        self._record_observe_delta(cycle=cycle, delta=delta)
        alerts = self._build_observe_alerts(cycle=cycle, opportunities=opportunities, delta=delta)
        self._emit_observe_alerts(alerts)
        promotion_alerts = self._build_promotion_watch_alerts(cycle=cycle, opportunities=opportunities)
        self._emit_promotion_watch_alerts(promotion_alerts)
        self._print_observe_result(result)
        self._previous_observe_candidates = {item.market_ticker: item for item in opportunities}

    def _run_paper_cycle(self, *, cycle: int, snapshots: list[MarketSnapshot]) -> None:
        started_at = time.time()
        if settings.paper_verbose_logs:
            self._print_paper_cycle_start(cycle)
        opportunities, diagnostics = self.strategy.analyze(snapshots)
        market_map = {market.market_ticker: market for market in snapshots}
        exit_decisions = self.paper_portfolio.inspect_exit_decisions(market_map, cycle)
        self.paper_portfolio.sync_marks(market_map, cycle)
        closed_trades = self.paper_portfolio.evaluate_exits(market_map, cycle)
        opened_trades: list[PaperTrade] = []
        recently_closed = {trade.market_ticker for trade in closed_trades}
        entry_attempts: list[dict] = []

        for candidate in opportunities:
            if candidate.market_ticker in recently_closed:
                entry_attempts.append(
                    {
                        "ticker": candidate.market_ticker,
                        "action": "skip",
                        "reason": "recently_closed_this_cycle",
                    }
                )
                continue
            if self.paper_portfolio.is_in_cooldown(candidate.market_ticker, cycle):
                entry_attempts.append(
                    {
                        "ticker": candidate.market_ticker,
                        "action": "skip",
                        "reason": "cooldown_active",
                        "cooldown_until": self.paper_portfolio.active_cooldowns(cycle).get(candidate.market_ticker),
                    }
                )
                continue
            market = market_map.get(candidate.market_ticker)
            if market is None:
                entry_attempts.append(
                    {
                        "ticker": candidate.market_ticker,
                        "action": "skip",
                        "reason": "market_missing_after_scan",
                    }
                )
                continue
            entry_decision = self.paper_portfolio.inspect_entry_decision(candidate, market, cycle)
            if not entry_decision.get("allowed"):
                entry_attempts.append(
                    {
                        "ticker": candidate.market_ticker,
                        "action": "skip",
                        **entry_decision,
                    }
                )
                continue
            trade = self.paper_portfolio.buy_yes(candidate, market, cycle)
            if trade is not None:
                opened_trades.append(trade)
                entry_attempts.append(
                    {
                        "ticker": candidate.market_ticker,
                        "action": "open",
                        **entry_decision,
                    }
                )
            else:
                entry_attempts.append(
                    {
                        "ticker": candidate.market_ticker,
                        "action": "skip",
                        "reason": "buy_yes_returned_none",
                    }
                )

        state = self.paper_portfolio.snapshot()
        result = PaperResult(
            cycle=cycle,
            scanned_count=len(snapshots),
            candidate_count=len(opportunities),
            opened_trades=opened_trades,
            closed_trades=closed_trades,
            cash=state.cash,
            equity=self.paper_portfolio.equity(),
            open_positions=len(state.positions),
            active_cooldowns=len(self.paper_portfolio.active_cooldowns(cycle)),
            duration_seconds=time.time() - started_at,
        )
        if settings.paper_verbose_logs:
            self._print_paper_verbose_cycle(
                cycle=cycle,
                snapshots=snapshots,
                diagnostics=diagnostics,
                exit_decisions=exit_decisions,
                closed_trades=closed_trades,
                entry_attempts=entry_attempts,
                state=state,
            )
        self._print_paper_result(result)
        self._record_paper_telemetry(result=result)

    def _apply_ticker_update(
        self,
        market_map: dict[str, MarketSnapshot],
        payload: dict,
        *,
        mode: str,
        verbose: bool,
    ) -> None:
        ticker = str(payload.get("market_ticker") or "")
        if not ticker:
            return
        existing = market_map.get(ticker)
        title = existing.title if existing else ""
        subtitle = existing.subtitle if existing else ""
        status = existing.status if existing else "active"
        close_time = existing.close_time if existing else ""
        raw_market = dict(existing.raw_market) if existing else {}
        raw_market.update(payload)
        market_map[ticker] = MarketSnapshot(
            market_ticker=ticker,
            title=title,
            subtitle=subtitle,
            status=status,
            last_price=_safe_float(payload.get("price_dollars") or payload.get("last_price_dollars")),
            yes_bid=_safe_float(payload.get("yes_bid_dollars")),
            yes_ask=_safe_float(payload.get("yes_ask_dollars")),
            volume=_safe_float(payload.get("volume_fp")),
            open_interest=_safe_float(payload.get("open_interest_fp")),
            best_yes_bid_size=existing.best_yes_bid_size if existing else 0.0,
            best_no_bid=existing.best_no_bid if existing else 0.0,
            best_no_bid_size=existing.best_no_bid_size if existing else 0.0,
            implied_yes_ask=existing.implied_yes_ask if existing else 0.0,
            implied_no_ask=existing.implied_no_ask if existing else 0.0,
            implied_yes_ask_size=existing.implied_yes_ask_size if existing else 0.0,
            yes_depth_contracts=existing.yes_depth_contracts if existing else 0.0,
            no_depth_contracts=existing.no_depth_contracts if existing else 0.0,
            book_tradeable=existing.book_tradeable if existing else False,
            close_time=close_time,
            raw_market=raw_market,
        )
        if verbose:
            print(
                f"[{mode}][stream] ticker={ticker} "
                f"bid={market_map[ticker].yes_bid:.3f} ask={market_map[ticker].yes_ask:.3f} "
                f"last={market_map[ticker].last_price:.3f} vol={market_map[ticker].volume:.2f}"
            )

    def _print_observe_result(self, result: ObserveResult) -> None:
        print(
            f"[observe] cycle={result.cycle} scanned={result.scanned_count} "
            f"warm={result.warm_count} quoted={result.quoted_count} "
            f"candidates={result.candidate_count} duration={result.duration_seconds:.2f}s"
        )
        for idx, item in enumerate(result.top_candidates, 1):
            print(
                f"  {idx}. {item.market_ticker} | px={item.last_price:.3f} "
                f"| side={item.trade_side.upper()} | entry={item.entry_price:.3f} | exit={item.exit_price:.3f} "
                f"| side_p={item.side_probability:.3f} | edge={item.edge_bps:+.0f}bps "
                f"| conf={item.confidence:.2f} | exec={'yes' if item.executable else 'no'} "
                f"| xq={item.execution_quality_score:.2f} "
                f"| exit_sz={item.exit_bid_size:.0f} entry_sz={item.entry_ask_size:.0f}"
            )

    def _print_observe_verbose_cycle(
        self,
        *,
        cycle: int,
        snapshots: list[MarketSnapshot],
        opportunities: list[ResearchCandidate],
        diagnostics: list[dict],
        delta: ObserveDelta,
    ) -> None:
        reason_counts: dict[str, int] = {}
        for row in diagnostics:
            reason = str(row.get("reason") or "unknown")
            reason_counts[reason] = reason_counts.get(reason, 0) + 1

        warm_markets = [
            market
            for market in snapshots
            if market.last_price > 0 or market.yes_bid > 0 or market.yes_ask > 0
        ]
        quoted_markets = [market for market in snapshots if market.yes_bid > 0 and market.yes_ask > 0]

        print(f"\n{'=' * 22} OBSERVE CYCLE {cycle} {'=' * 22}")
        print(
            "[observe][config] "
            f"seed_limit={settings.observe_seed_market_limit} tracked_limit={settings.observe_tracked_market_limit} "
            f"use_streams={settings.observe_use_streams} ask_only={settings.observe_allow_ask_only_signals} "
            f"flush={settings.observe_stream_flush_seconds:.2f}s "
            f"exec_min={settings.observe_execution_min_score:.2f} "
            f"bid_ratio_min={settings.observe_execution_min_bid_ratio:.2f}"
        )
        print(
            "[observe][prewarm] "
            f"markets_loaded={len(snapshots)} warm={len(warm_markets)} "
            f"quoted={len(quoted_markets)} candidates={len(opportunities)}"
        )
        for market in snapshots[:5]:
            print(
                f"  market {market.market_ticker} | status={market.status} "
                f"bid={market.yes_bid:.3f} ask={market.yes_ask:.3f} "
                f"last={market.last_price:.3f} vol={market.volume:.2f}"
            )
        if reason_counts:
            reason_summary = ", ".join(
                f"{reason}={count}" for reason, count in sorted(reason_counts.items(), key=lambda item: (-item[1], item[0]))
            )
            print(f"[observe][screen] {reason_summary}")
        self._print_observe_board(delta)
        if not opportunities:
            print("[observe][signals] no current opportunities passed the research screen")
            near_misses = [row for row in diagnostics if not row.get("accepted")][:5]
            for row in near_misses:
                print(
                    f"  miss {row['ticker']} | reason={row['reason']} "
                    f"ref={row['reference_price']:.3f} bid={row['yes_bid']:.3f} "
                    f"ask={row['yes_ask']:.3f} spread={row['spread']:.3f} vol={row['volume']:.2f}"
                )
            return
        print(f"[observe][signals] top={min(10, len(opportunities))}")
        for item in opportunities[:10]:
            event_memory = self._observe_memory_snapshot(item.market_ticker, side=item.trade_side)["event"]
            print(
                f"  opp {item.market_ticker} | strat={item.strategy} "
                f"side={item.trade_side.upper()} conf={item.confidence:.2f} "
                f"side_p={item.side_probability:.3f} entry={item.entry_price:.3f} "
                f"exit={item.exit_price:.3f} edge={item.edge_bps:+.0f}bps "
                f"exec={'yes' if item.executable else 'no'} xq={item.execution_quality_score:.2f} "
                f"mem={event_memory.get('trust_label', 'neutral')} "
                f"liq={item.liquidity_score:.2f} exit={item.exit_feasibility_score:.2f} "
                f"bid_support={item.bid_support_ratio:.2f} "
                f"exit_sz={item.exit_bid_size:.0f} entry_sz={item.entry_ask_size:.0f} "
                f"exit_depth={item.exit_depth_contracts:.0f} entry_depth={item.entry_depth_contracts:.0f} "
                f"ev={item.expected_value_per_contract:+.3f} "
                f"target={item.target_exit_price:.3f} stop={item.stop_loss_price:.3f}"
            )
            print(f"    thesis: {item.thesis}")
            print(f"    execution: {item.execution_notes}")
            print(f"    profit_taking: {item.profit_taking_strategy}")

    def _build_observe_delta(self, opportunities: list[ResearchCandidate]) -> ObserveDelta:
        current = {item.market_ticker: item for item in opportunities}
        previous = self._previous_observe_candidates

        new_candidates = [item for ticker, item in current.items() if ticker not in previous]
        dropped_candidates = [item for ticker, item in previous.items() if ticker not in current]

        improving_candidates: list[tuple[ResearchCandidate, float]] = []
        deteriorating_candidates: list[tuple[ResearchCandidate, float]] = []
        for ticker, item in current.items():
            prior = previous.get(ticker)
            if prior is None:
                continue
            edge_change = item.edge_bps - prior.edge_bps
            conf_change = (item.confidence - prior.confidence) * 100.0
            composite_change = edge_change + conf_change
            if composite_change > 1.0:
                improving_candidates.append((item, composite_change))
            elif composite_change < -1.0:
                deteriorating_candidates.append((item, composite_change))

        improving_candidates.sort(key=lambda row: row[1], reverse=True)
        deteriorating_candidates.sort(key=lambda row: row[1])
        strongest_edge = max(opportunities, key=self._observe_candidate_rank, default=None)
        strongest_confidence = max(
            opportunities,
            key=lambda item: (item.confidence, self._observe_candidate_rank(item)),
            default=None,
        )
        executable_candidates = [item for item in opportunities if item.executable]
        if executable_candidates:
            strongest_edge = max(
                executable_candidates,
                key=self._observe_candidate_rank,
            )
            strongest_confidence = max(
                executable_candidates,
                key=lambda item: (item.confidence, self._observe_candidate_rank(item)),
            )
        return ObserveDelta(
            new_candidates=new_candidates[:5],
            dropped_candidates=dropped_candidates[:5],
            improving_candidates=improving_candidates[:5],
            deteriorating_candidates=deteriorating_candidates[:5],
            strongest_edge=strongest_edge,
            strongest_confidence=strongest_confidence,
        )

    def _build_observe_alerts(
        self,
        *,
        cycle: int,
        opportunities: list[ResearchCandidate],
        delta: ObserveDelta,
    ) -> list[ObserveAlert]:
        improving_lookup = {item.market_ticker: score for item, score in delta.improving_candidates}
        new_tickers = {item.market_ticker for item in delta.new_candidates}
        alerts: list[ObserveAlert] = []
        next_active: set[str] = set()

        for item in opportunities:
            reasons: list[str] = []
            if item.edge_bps >= settings.observe_alert_min_edge_bps:
                reasons.append(f"edge>={settings.observe_alert_min_edge_bps:.0f}bps")
            if item.confidence >= settings.observe_alert_min_confidence:
                reasons.append(f"conf>={settings.observe_alert_min_confidence:.2f}")
            if item.executable:
                reasons.append("executable")

            improvement = float(improving_lookup.get(item.market_ticker, 0.0))
            trend_score = self._observe_trend_score(
                item,
                improvement_delta=improvement,
                is_new=item.market_ticker in new_tickers,
            )
            if trend_score >= settings.observe_alert_min_trend_score:
                reasons.append(f"trend>={settings.observe_alert_min_trend_score:.1f}")

            if not reasons:
                continue

            alert_key = f"{item.market_ticker}|{'|'.join(sorted(reasons))}"
            next_active.add(alert_key)
            if alert_key in self._active_observe_alerts:
                continue
            alerts.append(
                ObserveAlert(
                    cycle=cycle,
                    ticker=item.market_ticker,
                    reasons=reasons,
                    trend_score=round(trend_score, 2),
                    candidate=item,
                )
            )

        self._active_observe_alerts = next_active
        return alerts

    def _observe_trend_score(
        self,
        item: ResearchCandidate,
        *,
        improvement_delta: float,
        is_new: bool,
    ) -> float:
        score = 0.0
        score += max(item.edge_bps, 0.0) / 10.0
        score += item.confidence * 20.0
        score += item.execution_quality_score * 20.0
        score += item.bid_support_ratio * 10.0
        score += max(improvement_delta, 0.0) / 5.0
        memory = self._observe_memory_snapshot(item.market_ticker, side=item.trade_side)
        score += float(memory["event"].get("effective_score", 0.0) or 0.0) * 20.0
        score += float(memory["market"].get("effective_score", 0.0) or 0.0) * 10.0
        if memory["event"].get("trust_label") == "trusted":
            score += 5.0
        elif memory["event"].get("trust_label") == "avoid":
            score -= 7.5
        if is_new:
            score += 5.0
        if item.executable:
            score += 10.0
        return score

    def _emit_observe_alerts(self, alerts: list[ObserveAlert]) -> None:
        for alert in alerts:
            print(
                f"[observe][alert] ticker={alert.ticker} reasons={','.join(alert.reasons)} "
                f"trend={alert.trend_score:.1f} edge={alert.candidate.edge_bps:+.0f}bps "
                f"side={alert.candidate.trade_side.upper()} conf={alert.candidate.confidence:.2f} "
                f"entry={alert.candidate.entry_price:.3f} "
                f"exec={'yes' if alert.candidate.executable else 'no'} xq={alert.candidate.execution_quality_score:.2f}"
            )
            log.info(
                "Observe alert ticker=%s reasons=%s trend=%.1f edge=%.1fbps side=%s conf=%.2f entry=%.3f exec=%s xq=%.2f",
                alert.ticker,
                ",".join(alert.reasons),
                alert.trend_score,
                alert.candidate.edge_bps,
                alert.candidate.trade_side,
                alert.candidate.confidence,
                alert.candidate.entry_price,
                alert.candidate.executable,
                alert.candidate.execution_quality_score,
            )
            append_jsonl(
                str(settings.observe_alert_log_file),
                {
                    "recorded_at": datetime.now(timezone.utc).isoformat(),
                    "cycle": alert.cycle,
                    "ticker": alert.ticker,
                    "reasons": alert.reasons,
                    "trend_score": alert.trend_score,
                    "candidate": alert.candidate.model_dump(),
                },
            )

    def _build_promotion_watch_alerts(
        self,
        *,
        cycle: int,
        opportunities: list[ResearchCandidate],
    ) -> list[PromotionWatchAlert]:
        if not settings.live_capable_watch_enabled:
            self._active_promotion_alerts = set()
            return []

        alerts: list[PromotionWatchAlert] = []
        next_active: set[str] = set()
        max_blockers = max(1, settings.live_capable_watch_max_blockers)

        for item in opportunities:
            tradeable_now = bool(item.executable)
            history = execution_history_gate(item.model_dump(), memory=self.observe_memory)
            blockers: list[str] = []
            if not tradeable_now:
                blockers.append("not_tradeable_now")
            if not history.get("eligible"):
                blockers.append(str(history.get("reason") or "history_gate_failed"))
            blockers = list(dict.fromkeys(blockers))
            if not blockers or len(blockers) > max_blockers:
                continue

            alert_key = f"{item.market_ticker}|{'|'.join(blockers)}"
            next_active.add(alert_key)
            if alert_key in self._active_promotion_alerts:
                continue
            alerts.append(
                PromotionWatchAlert(
                    cycle=cycle,
                    ticker=item.market_ticker,
                    blockers=blockers,
                    candidate=item,
                    execution_history=history,
                )
            )

        self._active_promotion_alerts = next_active
        return alerts

    def _emit_promotion_watch_alerts(self, alerts: list[PromotionWatchAlert]) -> None:
        for alert in alerts:
            print(
                f"[observe][promotion] ticker={alert.ticker} blockers={','.join(alert.blockers)} "
                f"side={alert.candidate.trade_side.upper()} edge={alert.candidate.edge_bps:+.0f}bps "
                f"conf={alert.candidate.confidence:.2f} xq={alert.candidate.execution_quality_score:.2f} "
                f"hist_samples={int(alert.execution_history.get('sample_count', 0) or 0)} "
                f"hist_score={float(alert.execution_history.get('effective_score', 0.0) or 0.0):.2f} "
                f"family_score={float(alert.execution_history.get('family_score', 0.0) or 0.0):.2f}"
            )
            log.info(
                "Observe promotion ticker=%s blockers=%s side=%s edge=%.1fbps conf=%.2f xq=%.2f hist_samples=%s hist_score=%.2f family_score=%.2f",
                alert.ticker,
                ",".join(alert.blockers),
                alert.candidate.trade_side,
                alert.candidate.edge_bps,
                alert.candidate.confidence,
                alert.candidate.execution_quality_score,
                int(alert.execution_history.get("sample_count", 0) or 0),
                float(alert.execution_history.get("effective_score", 0.0) or 0.0),
                float(alert.execution_history.get("family_score", 0.0) or 0.0),
            )
            append_jsonl(
                str(settings.live_capable_watch_log_file),
                {
                    "recorded_at": datetime.now(timezone.utc).isoformat(),
                    "cycle": alert.cycle,
                    "ticker": alert.ticker,
                    "blockers": alert.blockers,
                    "candidate": alert.candidate.model_dump(),
                    "execution_history": alert.execution_history,
                },
            )

    def _print_observe_board(self, delta: ObserveDelta) -> None:
        if (
            not delta.new_candidates
            and not delta.dropped_candidates
            and not delta.improving_candidates
            and not delta.deteriorating_candidates
            and delta.strongest_edge is None
            and delta.strongest_confidence is None
        ):
            return
        print("[observe][board]")
        if delta.strongest_edge is not None:
            item = delta.strongest_edge
            event_memory = self._observe_memory_snapshot(item.market_ticker, side=item.trade_side)["event"]
            print(
                f"  best_edge {item.market_ticker} | edge={item.edge_bps:+.0f}bps "
                f"side={item.trade_side.upper()} conf={item.confidence:.2f} "
                f"entry={item.entry_price:.3f} side_p={item.side_probability:.3f} "
                f"exec={'yes' if item.executable else 'no'} xq={item.execution_quality_score:.2f} "
                f"mem={event_memory.get('trust_label', 'neutral')}"
            )
        if delta.strongest_confidence is not None:
            item = delta.strongest_confidence
            event_memory = self._observe_memory_snapshot(item.market_ticker, side=item.trade_side)["event"]
            print(
                f"  best_conf {item.market_ticker} | conf={item.confidence:.2f} "
                f"side={item.trade_side.upper()} edge={item.edge_bps:+.0f}bps entry={item.entry_price:.3f} "
                f"exec={'yes' if item.executable else 'no'} xq={item.execution_quality_score:.2f} "
                f"mem={event_memory.get('trust_label', 'neutral')}"
            )
        for item in delta.new_candidates:
            print(
                f"  new {item.market_ticker} | strat={item.strategy} "
                f"edge={item.edge_bps:+.0f}bps conf={item.confidence:.2f} "
                f"exec={'yes' if item.executable else 'no'} xq={item.execution_quality_score:.2f}"
            )
        for item, score in delta.improving_candidates:
            print(
                f"  improving {item.market_ticker} | delta={score:+.1f} "
                f"edge={item.edge_bps:+.0f}bps conf={item.confidence:.2f} "
                f"exec={'yes' if item.executable else 'no'} xq={item.execution_quality_score:.2f}"
            )
        for item, score in delta.deteriorating_candidates:
            print(
                f"  deteriorating {item.market_ticker} | delta={score:+.1f} "
                f"edge={item.edge_bps:+.0f}bps conf={item.confidence:.2f} "
                f"exec={'yes' if item.executable else 'no'} xq={item.execution_quality_score:.2f}"
            )
        for item in delta.dropped_candidates:
            print(
                f"  dropped {item.market_ticker} | last_edge={item.edge_bps:+.0f}bps "
                f"last_conf={item.confidence:.2f} exec={'yes' if item.executable else 'no'} "
                f"last_xq={item.execution_quality_score:.2f}"
            )

    def _select_observe_markets(self, snapshots: list[MarketSnapshot]) -> list[MarketSnapshot]:
        tracked_limit = max(1, settings.observe_tracked_market_limit)
        ranked = sorted(snapshots, key=self._observe_market_score, reverse=True)
        base_max_per_event = max(1, settings.observe_max_markets_per_event)
        selected: list[MarketSnapshot] = []
        counts_by_event: dict[str, int] = {}

        for market in ranked:
            event_key = self._observe_event_key(market)
            event_memory = summarize_memory_entry(self.observe_memory.payload.get("events", {}).get(event_key))
            event_limit = self._observe_event_limit(event_memory, base_max_per_event=base_max_per_event)
            current = counts_by_event.get(event_key, 0)
            if current >= event_limit:
                continue
            selected.append(market)
            counts_by_event[event_key] = current + 1
            if len(selected) >= tracked_limit:
                break

        if len(selected) < tracked_limit:
            selected_tickers = {market.market_ticker for market in selected}
            for market in ranked:
                if market.market_ticker in selected_tickers:
                    continue
                selected.append(market)
                if len(selected) >= tracked_limit:
                    break

        if not selected:
            return snapshots[:tracked_limit]
        return selected

    def _observe_event_limit(self, event_memory: dict[str, object], *, base_max_per_event: int) -> int:
        trust_label = str(event_memory.get("trust_label") or "neutral")
        tradable_family_score = float(event_memory.get("tradable_family_score", 0.0) or 0.0)
        if trust_label == "trusted":
            weighted_bonus = int(
                round(
                    max(0.0, tradable_family_score)
                    * max(0.0, settings.observe_tradable_family_bonus_weight)
                )
            )
            return max(
                1,
                base_max_per_event
                + max(0, settings.observe_trusted_event_bonus_slots)
                + max(0, weighted_bonus),
            )
        if trust_label == "avoid":
            return max(1, base_max_per_event - max(0, settings.observe_avoid_event_penalty_slots))
        return base_max_per_event

    def _enrich_observe_candidates_with_orderbooks(
        self,
        *,
        snapshots: list[MarketSnapshot],
        opportunities: list[ResearchCandidate],
    ) -> tuple[list[MarketSnapshot], list[ResearchCandidate], list[dict]]:
        if not self.client.is_authenticated():
            return snapshots, opportunities, []
        enrich_top_n = max(0, settings.observe_orderbook_enrich_top_n)
        if enrich_top_n <= 0 or not opportunities:
            return snapshots, opportunities, []

        snapshot_map = {market.market_ticker: market for market in snapshots}
        enriched_count = 0
        diagnostics: list[dict] = []
        for candidate in opportunities[:enrich_top_n]:
            market = snapshot_map.get(candidate.market_ticker)
            if market is None:
                continue
            try:
                orderbook = self.client.get_market_orderbook(candidate.market_ticker)
            except httpx.HTTPError as exc:
                diagnostics.append(
                    {
                        "ticker": candidate.market_ticker,
                        "accepted": True,
                        "reason": f"orderbook_fetch_failed:{exc.__class__.__name__}",
                    }
                )
                continue
            summary = summarize_orderbook(orderbook)
            market.raw_market["orderbook_summary"] = summary
            market.best_yes_bid_size = _safe_float(summary.get("best_yes_bid_size"))
            market.best_no_bid = _safe_float(summary.get("best_no_bid"))
            market.best_no_bid_size = _safe_float(summary.get("best_no_bid_size"))
            market.implied_yes_ask = _safe_float(summary.get("implied_yes_ask"))
            market.implied_no_ask = _safe_float(summary.get("implied_no_ask"))
            market.implied_yes_ask_size = _safe_float(summary.get("implied_yes_ask_size"))
            market.yes_depth_contracts = _safe_float(summary.get("yes_depth_contracts"))
            market.no_depth_contracts = _safe_float(summary.get("no_depth_contracts"))
            market.book_tradeable = bool(summary.get("tradeable"))
            if market.implied_yes_ask > 0:
                market.yes_ask = market.implied_yes_ask
            memory_score = self._observe_memory_score_from_summary(summary)
            self.observe_memory.record(
                market_ticker=market.market_ticker,
                event_key=self._observe_event_key(market),
                score=memory_score,
                tradeable=bool(summary.get("tradeable")),
                side=candidate.trade_side,
            )
            enriched_count += 1
            diagnostics.append(
                {
                    "ticker": candidate.market_ticker,
                    "accepted": True,
                    "reason": "orderbook_enriched",
                    "tradeable": market.book_tradeable,
                    "best_yes_bid_size": round(market.best_yes_bid_size, 2),
                    "implied_yes_ask_size": round(market.implied_yes_ask_size, 2),
                    "yes_depth_contracts": round(market.yes_depth_contracts, 2),
                    "no_depth_contracts": round(market.no_depth_contracts, 2),
                    "memory_score": round(memory_score, 3),
                }
            )

        if enriched_count == 0:
            return snapshots, opportunities, diagnostics
        refreshed_opportunities, refreshed_diagnostics = self.strategy.analyze(
            list(snapshot_map.values()),
            allow_ask_only=settings.observe_allow_ask_only_signals,
        )
        return list(snapshot_map.values()), refreshed_opportunities, refreshed_diagnostics + diagnostics
        return selected

    def _reseed_observe_markets(
        self,
        *,
        previous_market_map: dict[str, MarketSnapshot] | None,
    ) -> tuple[dict[str, MarketSnapshot], list[str]]:
        snapshots = self.scan_for_observe()
        next_market_map = {market.market_ticker: market for market in snapshots}
        if previous_market_map:
            for ticker, market in previous_market_map.items():
                next_market_map.setdefault(ticker, market)

        tracked_tickers = [market.market_ticker for market in snapshots if market.market_ticker]
        if previous_market_map is None:
            print(
                f"[observe][stream] enabled=true tracked_markets={len(tracked_tickers)} "
                f"flush={settings.observe_stream_flush_seconds:.2f}s reseed={settings.observe_reseed_seconds:.0f}s"
            )
            log.info(
                "Observe stream enabled | tracked_markets=%s flush=%.2fs reseed=%.0fs",
                len(tracked_tickers),
                settings.observe_stream_flush_seconds,
                settings.observe_reseed_seconds,
            )
        else:
            prior_tickers = set(previous_market_map)
            next_ticker_set = set(tracked_tickers)
            added = sorted(next_ticker_set - prior_tickers)
            removed = sorted(prior_tickers - next_ticker_set)
            print(
                f"[observe][reseed] tracked={len(tracked_tickers)} added={len(added)} removed={len(removed)}"
            )
            if settings.observe_verbose_logs:
                for ticker in added[:5]:
                    print(f"  added {ticker}")
                for ticker in removed[:5]:
                    print(f"  removed {ticker}")
            log.info(
                "Observe reseed | tracked=%s added=%s removed=%s",
                len(tracked_tickers),
                len(added),
                len(removed),
            )
        return next_market_map, tracked_tickers

    def _observe_market_score(self, market: MarketSnapshot) -> tuple[float, ...]:
        quoted = 1.0 if market.yes_bid > 0 and market.yes_ask > 0 else 0.0
        has_last = 1.0 if market.last_price > 0 else 0.0
        has_ask = 1.0 if market.yes_ask > 0 else 0.0
        activity = min(1.0, market.volume / 500.0)
        interest = min(1.0, market.open_interest / 500.0)
        usable_price = 1.0 if settings.research_price_floor <= max(market.last_price, market.yes_ask) <= settings.research_price_ceiling else 0.0
        live_print = 1.0 if market.last_price > 0 and market.volume > 0 else 0.0
        memory_bias = self.observe_memory.score(
            market_ticker=market.market_ticker,
            event_key=self._observe_event_key(market),
        )
        simple_title = self._observe_title_quality(market)
        tightness = 0.0
        if market.yes_bid > 0 and market.yes_ask > 0:
            tightness = 1.0 - min(1.0, (market.yes_ask - market.yes_bid) / max(settings.paper_max_spread, 0.0001))
        bid_support = min(1.0, market.yes_bid / max(market.yes_ask, 0.01)) if market.yes_bid > 0 and market.yes_ask > 0 else 0.0
        last_reference = market.last_price if market.last_price > 0 else market.yes_ask
        center_bias = 1.0 - min(1.0, abs(last_reference - 0.5) / 0.5) if last_reference > 0 else 0.0
        return (
            quoted,
            live_print,
            memory_bias,
            simple_title,
            bid_support,
            tightness,
            has_last,
            has_ask,
            usable_price,
            activity,
            interest,
            center_bias,
        )

    def _observe_event_key(self, market: MarketSnapshot) -> str:
        event_ticker = str(market.raw_market.get("event_ticker") or "").strip()
        if event_ticker:
            return event_ticker
        ticker = market.market_ticker.strip()
        if "-" in ticker:
            return ticker.rsplit("-", 1)[0]
        return ticker

    def _observe_title_quality(self, market: MarketSnapshot) -> float:
        title = str(market.title or market.subtitle or "").strip()
        if not title:
            return 0.0
        leg_count = title.count(",") + 1
        preferred_legs = max(1, settings.observe_prefer_max_title_legs)
        leg_score = max(0.0, 1.0 - max(0, leg_count - preferred_legs) / max(preferred_legs, 1))
        title_len = len(title)
        length_penalty = min(1.0, max(0.0, (title_len - 120) / 180.0))
        return max(0.0, leg_score - (0.5 * length_penalty))

    def _observe_memory_snapshot(self, market_ticker: str, side: str | None = None) -> dict[str, dict]:
        event_key = self.observe_memory.event_key_for_ticker(market_ticker)
        market_entry = self.observe_memory.get_market_entry(market_ticker, side=side)
        event_entry = self.observe_memory.get_event_entry(event_key, side=side)
        return {
            "market": summarize_memory_entry(market_entry),
            "event": summarize_memory_entry(event_entry),
        }

    def _observe_candidate_rank(self, item: ResearchCandidate) -> tuple[float, ...]:
        memory = self._observe_memory_snapshot(item.market_ticker, side=item.trade_side)
        event_memory = memory["event"]
        market_memory = memory["market"]
        trust_bonus = 0.0
        if event_memory.get("trust_label") == "trusted":
            trust_bonus = 0.05
        elif event_memory.get("trust_label") == "avoid":
            trust_bonus = -0.05
        return (
            float(item.executable),
            item.execution_quality_score + trust_bonus,
            item.edge_bps + (event_memory.get("effective_score", 0.0) * 100.0),
            item.confidence + (market_memory.get("effective_score", 0.0) * 0.25),
        )

    def _observe_memory_score_from_summary(self, summary: dict) -> float:
        yes_score = self._observe_side_memory_score(
            entry_price=_safe_float(summary.get("implied_yes_ask")),
            exit_price=_safe_float(summary.get("best_yes_bid")),
            entry_size=_safe_float(summary.get("implied_yes_ask_size")),
            exit_size=_safe_float(summary.get("best_yes_bid_size")),
            entry_depth=_safe_float(summary.get("no_depth_contracts")),
            exit_depth=_safe_float(summary.get("yes_depth_contracts")),
        )
        no_score = self._observe_side_memory_score(
            entry_price=_safe_float(summary.get("implied_no_ask")),
            exit_price=_safe_float(summary.get("best_no_bid")),
            entry_size=_safe_float(summary.get("implied_no_ask_size")),
            exit_size=_safe_float(summary.get("best_no_bid_size")),
            entry_depth=_safe_float(summary.get("yes_depth_contracts")),
            exit_depth=_safe_float(summary.get("no_depth_contracts")),
        )
        return max(yes_score, no_score)

    def _observe_side_memory_score(
        self,
        *,
        entry_price: float,
        exit_price: float,
        entry_size: float,
        exit_size: float,
        entry_depth: float,
        exit_depth: float,
    ) -> float:
        if entry_price <= 0:
            return 0.0
        bid_support = min(1.0, exit_price / entry_price) if exit_price > 0 else 0.0
        entry_size_score = min(1.0, entry_size / max(settings.live_assist_min_top_book_contracts, 1.0))
        exit_size_score = min(1.0, exit_size / max(settings.live_assist_min_top_book_contracts, 1.0))
        entry_depth_score = min(1.0, entry_depth / max(settings.live_assist_min_depth_contracts, 1.0))
        exit_depth_score = min(1.0, exit_depth / max(settings.live_assist_min_depth_contracts, 1.0))
        return max(
            0.0,
            min(
                1.0,
                (0.30 * bid_support)
                + (0.20 * entry_size_score)
                + (0.20 * exit_size_score)
                + (0.15 * entry_depth_score)
                + (0.15 * exit_depth_score),
            ),
        )

    def _print_paper_result(self, result: PaperResult) -> None:
        print(
            f"[paper] cycle={result.cycle} scanned={result.scanned_count} "
            f"candidates={result.candidate_count} opened={len(result.opened_trades)} "
            f"closed={len(result.closed_trades)} cash={result.cash:.2f} "
            f"equity={result.equity:.2f} positions={result.open_positions} "
            f"cooldowns={result.active_cooldowns} "
            f"duration={result.duration_seconds:.2f}s"
        )
        log.info(
            "Paper cycle=%s scanned=%s candidates=%s opened=%s closed=%s cash=%.2f equity=%.2f positions=%s cooldowns=%s duration=%.2fs",
            result.cycle,
            result.scanned_count,
            result.candidate_count,
            len(result.opened_trades),
            len(result.closed_trades),
            result.cash,
            result.equity,
            result.open_positions,
            result.active_cooldowns,
            result.duration_seconds,
        )
        for trade in result.opened_trades:
            print(
                f"  OPEN {trade.market_ticker} | contracts={trade.contracts} "
                f"| price={trade.price:.3f} | notional={trade.notional:.2f}"
            )
            log.info(
                "Paper OPEN ticker=%s contracts=%s price=%.3f notional=%.2f",
                trade.market_ticker,
                trade.contracts,
                trade.price,
                trade.notional,
            )
        for trade in result.closed_trades:
            print(
                f"  CLOSE {trade.market_ticker} | contracts={trade.contracts} "
                f"| price={trade.price:.3f} | pnl={trade.realized_pnl:+.2f} "
                f"| reason={trade.reason}"
            )
            log.info(
                "Paper CLOSE ticker=%s contracts=%s price=%.3f pnl=%+.2f reason=%s",
                trade.market_ticker,
                trade.contracts,
                trade.price,
                trade.realized_pnl,
                trade.reason,
            )

    def _print_paper_cycle_start(self, cycle: int) -> None:
        print(f"\n{'=' * 24} PAPER CYCLE {cycle} {'=' * 24}")
        print(
            "[paper][config] "
            f"limit={settings.research_market_limit} poll={settings.paper_poll_seconds}s "
            f"use_streams={settings.paper_use_streams} "
            f"max_positions={settings.paper_max_open_positions} alloc={settings.paper_allocation_per_trade:.2f} "
            f"pt={settings.paper_profit_take_pct:.2%} sl={settings.paper_stop_loss_pct:.2%}"
        )

    def _print_paper_verbose_cycle(
        self,
        *,
        cycle: int,
        snapshots: list[MarketSnapshot],
        diagnostics: list[dict],
        exit_decisions: list[dict],
        closed_trades: list[PaperTrade],
        entry_attempts: list[dict],
        state,
    ) -> None:
        print(f"[paper][scan] received {len(snapshots)} markets from Kalshi")
        for market in snapshots[:5]:
            print(
                f"  market {market.market_ticker} | status={market.status} "
                f"bid={market.yes_bid:.3f} ask={market.yes_ask:.3f} "
                f"last={market.last_price:.3f} vol={market.volume:.2f}"
            )

        accepted = [row for row in diagnostics if row["accepted"]]
        rejected = [row for row in diagnostics if not row["accepted"]]
        rejection_counts: dict[str, int] = {}
        for row in rejected:
            rejection_counts[row["reason"]] = rejection_counts.get(row["reason"], 0) + 1
        print(
            f"[paper][screen] accepted={len(accepted)} rejected={len(rejected)} "
            f"reasons={rejection_counts}"
        )
        for row in accepted[:5]:
            print(
                f"  accept {row['ticker']} | ref={row['reference_price']:.3f} "
                f"bid={row['yes_bid']:.3f} ask={row['yes_ask']:.3f} "
                f"spread={row['spread']:.3f} vol={row['volume']:.2f}"
            )
        for row in rejected[:5]:
            print(
                f"  reject {row['ticker']} | reason={row['reason']} "
                f"ref={row['reference_price']:.3f} bid={row['yes_bid']:.3f} "
                f"ask={row['yes_ask']:.3f} spread={row['spread']:.3f} vol={row['volume']:.2f}"
            )

        print(f"[paper][positions] open_before_entries={len(state.positions) + len(closed_trades) - 0}")
        if exit_decisions:
            for row in exit_decisions:
                print(
                    f"  exit_check {row['ticker']} | action={row['action']} reason={row['reason']} "
                    f"entry={row.get('entry_price', 0):.3f} exit={row.get('exit_price', 0):.3f} "
                    f"gross_pnl={row.get('gross_pnl_pct', 0):+.2f}% hold_cycles={row.get('hold_cycles', 0)}"
                )
        else:
            print("  no open positions to evaluate for exit")

        print(f"[paper][entries] evaluated={len(entry_attempts)}")
        for row in entry_attempts[:10]:
            if row["action"] == "open":
                print(
                    f"  entry_open {row['ticker']} | price={row.get('price', 0):.3f} "
                    f"contracts={row.get('contracts', 0)} total_cost={row.get('total_cost', 0):.2f}"
                )
            else:
                extra = ""
                if "cooldown_until" in row:
                    extra = f" cooldown_until={row['cooldown_until']}"
                if "cash" in row and "total_cost" in row:
                    extra = f" cash={row['cash']:.2f} need={row['total_cost']:.2f}"
                print(f"  entry_skip {row['ticker']} | reason={row.get('reason','unknown')}{extra}")

        cooldowns = self.paper_portfolio.active_cooldowns(cycle)
        print(
            f"[paper][state] cash={state.cash:.2f} realized={state.realized_pnl:.2f} "
            f"open_positions={len(state.positions)} cooldowns={cooldowns}"
        )

    def _record_observe_result(self, result: ObserveResult) -> None:
        append_jsonl(
            str(settings.observe_log_file),
            {
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                "cycle": result.cycle,
                "scanned_count": result.scanned_count,
                "candidate_count": result.candidate_count,
                "duration_seconds": round(result.duration_seconds, 3),
                "top_candidates": [candidate.model_dump() for candidate in result.top_candidates],
            },
        )

    def _record_observe_delta(self, *, cycle: int, delta: ObserveDelta) -> None:
        append_jsonl(
            str(settings.observe_delta_log_file),
            {
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                "cycle": cycle,
                "strongest_edge": (
                    delta.strongest_edge.model_dump() if delta.strongest_edge is not None else None
                ),
                "strongest_confidence": (
                    delta.strongest_confidence.model_dump() if delta.strongest_confidence is not None else None
                ),
                "new_candidates": [item.model_dump() for item in delta.new_candidates],
                "dropped_candidates": [item.model_dump() for item in delta.dropped_candidates],
                "improving_candidates": [
                    {"delta_score": round(score, 2), "candidate": item.model_dump()}
                    for item, score in delta.improving_candidates
                ],
                "deteriorating_candidates": [
                    {"delta_score": round(score, 2), "candidate": item.model_dump()}
                    for item, score in delta.deteriorating_candidates
                ],
            },
        )

    def _print_http_error(self, exc: httpx.HTTPStatusError, mode: str = "observe") -> None:
        status = exc.response.status_code
        print(f"[{mode}] http_status={status} url={exc.request.url}")
        log.error("%s http_status=%s url=%s", mode, status, exc.request.url)
        if status in {401, 403}:
            print(f"[{mode}] Kalshi rejected unauthenticated access. Add API keys to continue.")
        else:
            body = exc.response.text.strip()
            if body:
                print(f"[{mode}] response={body[:400]}")
                log.error("%s response=%s", mode, body[:400])

    def _record_paper_telemetry(self, *, result: PaperResult) -> None:
        append_jsonl(
            str(settings.paper_telemetry_file),
            {
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                "cycle": result.cycle,
                "scanned_count": result.scanned_count,
                "candidate_count": result.candidate_count,
                "opened_count": len(result.opened_trades),
                "closed_count": len(result.closed_trades),
                "cash": round(result.cash, 2),
                "equity": round(result.equity, 2),
                "open_positions": result.open_positions,
                "active_cooldowns": result.active_cooldowns,
                "duration_seconds": round(result.duration_seconds, 3),
                "stream_mode": bool(settings.paper_use_streams and self.client.is_authenticated()),
                "opened_trades": [trade.model_dump() for trade in result.opened_trades],
                "closed_trades": [trade.model_dump() for trade in result.closed_trades],
            },
        )


def _safe_float(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
