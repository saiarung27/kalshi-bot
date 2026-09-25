from __future__ import annotations

import json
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
from kalshi_bot.utils.persistence import append_jsonl, atomic_write_json, load_json_file


@dataclass(slots=True)
class ObserveResult:
    cycle: int
    scanned_count: int
    candidate_count: int
    warm_count: int
    quoted_count: int
    tradeable_count: int
    quoted_blocked_count: int
    sane_quoted_blocked_count: int
    ask_only_watchlist_count: int
    quoted_blocked_blockers: dict[str, int]
    screen_reason_counts: dict[str, int]
    duration_seconds: float
    top_candidates: list[ResearchCandidate]
    top_tradeable_candidates: list[ResearchCandidate]
    top_quoted_blocked_candidates: list[ResearchCandidate]
    top_watchlist_candidates: list[ResearchCandidate]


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
    entry_attempts: list[dict]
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
        self._observe_blocker_weights_cache: dict[str, float] | None = None
        self._observe_reason_counts_cache: dict[str, int] | None = None
        self._observe_near_miss_bias_cache: dict[str, dict[str, float]] | None = None
        self._observe_near_miss_family_memory_cache: dict | None = None

    def scan(self, *, limit: int | None = None) -> list[MarketSnapshot]:
        markets = self.client.get_markets_list(limit=limit or settings.research_market_limit)
        return self._snapshots_from_markets(markets)

    def scan_for_observe(self) -> list[MarketSnapshot]:
        self._observe_blocker_weights_cache = None
        self._observe_reason_counts_cache = None
        self._observe_near_miss_bias_cache = None
        event_markets = self._observe_event_seed_markets()
        seed_pages = max(1, settings.observe_seed_market_pages)
        markets = self.client.get_markets_paginated(
            limit=settings.observe_seed_market_limit,
            status="open",
            max_pages=seed_pages,
        )
        snapshots = self._snapshots_from_markets(self._dedupe_markets(event_markets + markets))
        snapshots = self._probe_observe_seed_orderbooks(snapshots)
        return self._select_observe_markets(snapshots)

    def scan_for_paper(self) -> list[MarketSnapshot]:
        if settings.paper_use_observe_universe:
            return self.scan_for_observe()
        return self.scan()

    def _observe_event_seed_markets(self) -> list[dict]:
        event_limit = max(0, settings.observe_event_seed_limit)
        if event_limit <= 0:
            return []
        try:
            events = self.client.get_events(limit=event_limit, status="open", with_nested_markets=True)
        except Exception:
            return []

        markets: list[dict] = []
        for event in events:
            event_ticker = str(event.get("event_ticker") or event.get("ticker") or "")
            event_title = str(event.get("title") or "")
            event_category = str(event.get("category") or event.get("category_slug") or "")
            for market in event.get("markets") or []:
                if not isinstance(market, dict):
                    continue
                seeded_market = dict(market)
                seeded_market.setdefault("event_ticker", event_ticker)
                seeded_market["_event_title"] = event_title
                seeded_market["_event_category"] = event_category
                seeded_market["_observe_seed_source"] = "events"
                markets.append(seeded_market)
        return markets

    def _dedupe_markets(self, markets: list[dict]) -> list[dict]:
        deduped: list[dict] = []
        seen: set[str] = set()
        for market in markets:
            ticker = str(market.get("ticker") or "")
            if not ticker or ticker in seen:
                continue
            deduped.append(market)
            seen.add(ticker)
        return deduped

    def _snapshots_from_markets(self, markets: list[dict]) -> list[MarketSnapshot]:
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
                                if tracked_tickers:
                                    cycle += 1
                                    self._run_observe_cycle(cycle=cycle, snapshots=list(market_map.values()))
                                    last_run_at = time.time()
                                    started = True
                                    if max_cycles > 0 and cycle >= max_cycles:
                                        return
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
                            if tracked_tickers:
                                cycle += 1
                                self._run_observe_cycle(cycle=cycle, snapshots=list(market_map.values()))
                                last_run_at = time.time()
                                started = True
                                if max_cycles > 0 and cycle >= max_cycles:
                                    return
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
                self._run_paper_cycle(cycle=cycle, snapshots=self.scan_for_paper())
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
        snapshots = self.scan_for_paper()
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
            diagnostics=diagnostics,
        )
        delta = self._build_observe_delta(opportunities)
        tradeable_candidates = [item for item in opportunities if item.executable]
        quoted_blocked_candidates = sorted(
            (item for item in opportunities if self._is_quoted_blocked_candidate(item)),
            key=self._observe_quoted_blocked_rank,
            reverse=True,
        )
        sane_quoted_blocked_candidates = [
            item for item in quoted_blocked_candidates if self._is_sane_quoted_blocked_candidate(item)
        ]
        watchlist_candidates = [item for item in opportunities if item.market_regime == "ask_only_watchlist"]
        quoted_blocker_counts = self._summarize_quoted_blocked_blockers(quoted_blocked_candidates)
        screen_reason_counts = self._summarize_diagnostic_reasons(diagnostics)
        warm_count = sum(1 for market in snapshots if market.last_price > 0 or market.yes_ask > 0 or market.yes_bid > 0)
        quoted_count = sum(1 for market in snapshots if market.yes_bid > 0 and market.yes_ask > 0)
        result = ObserveResult(
            cycle=cycle,
            scanned_count=len(snapshots),
            candidate_count=len(opportunities),
            warm_count=warm_count,
            quoted_count=quoted_count,
            tradeable_count=len(tradeable_candidates),
            quoted_blocked_count=len(quoted_blocked_candidates),
            sane_quoted_blocked_count=len(sane_quoted_blocked_candidates),
            ask_only_watchlist_count=len(watchlist_candidates),
            quoted_blocked_blockers=quoted_blocker_counts,
            screen_reason_counts=screen_reason_counts,
            duration_seconds=time.time() - started_at,
            top_candidates=opportunities[:5],
            top_tradeable_candidates=tradeable_candidates[:5],
            top_quoted_blocked_candidates=sane_quoted_blocked_candidates[:5],
            top_watchlist_candidates=watchlist_candidates[:5],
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
        self._record_observe_near_misses(cycle=cycle, diagnostics=diagnostics)
        self._record_observe_family_graduations(opportunities)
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
                        "candidate": candidate.model_dump(),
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
                        "candidate": candidate.model_dump(),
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
                        "candidate": candidate.model_dump(),
                    }
                )
                continue
            entry_decision = self.paper_portfolio.inspect_entry_decision(candidate, market, cycle)
            if not entry_decision.get("allowed"):
                entry_attempts.append(
                    {
                        "ticker": candidate.market_ticker,
                        "action": "skip",
                        "candidate": candidate.model_dump(),
                        **entry_decision,
                    }
                )
                continue
            trade = self.paper_portfolio.enter_position(candidate, market, cycle)
            if trade is not None:
                opened_trades.append(trade)
                entry_attempts.append(
                    {
                        "ticker": candidate.market_ticker,
                        "action": "open",
                        "candidate": candidate.model_dump(),
                        **entry_decision,
                    }
                )
            else:
                entry_attempts.append(
                    {
                        "ticker": candidate.market_ticker,
                        "action": "skip",
                        "reason": "enter_position_returned_none",
                        "candidate": candidate.model_dump(),
                    }
                )

        state = self.paper_portfolio.snapshot()
        result = PaperResult(
            cycle=cycle,
            scanned_count=len(snapshots),
            candidate_count=len(opportunities),
            opened_trades=opened_trades,
            closed_trades=closed_trades,
            entry_attempts=entry_attempts,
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
        self._record_calibration_journal(result=result)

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
            f"candidates={result.candidate_count} tradeable={result.tradeable_count} "
            f"quoted_blocked={result.quoted_blocked_count} sane_quoted_blocked={result.sane_quoted_blocked_count} "
            f"ask_only={result.ask_only_watchlist_count} "
            f"duration={result.duration_seconds:.2f}s"
        )
        if result.screen_reason_counts:
            theme_summary = ", ".join(
                f"{name}={count}"
                for name, count in sorted(result.screen_reason_counts.items(), key=lambda row: (-row[1], row[0]))[:4]
            )
            print(f"  [screen_themes] {theme_summary}")
        if result.quoted_blocked_blockers:
            blocker_summary = ", ".join(
                f"{name}={count}"
                for name, count in sorted(result.quoted_blocked_blockers.items(), key=lambda row: (-row[1], row[0]))[:6]
            )
            print(f"  [quoted_blocked_reasons] {blocker_summary}")
        self._print_observe_bucket("tradeable_now", result.top_tradeable_candidates)
        self._print_observe_bucket("quoted_blocked", result.top_quoted_blocked_candidates)
        self._print_observe_bucket("ask_only_watchlist", result.top_watchlist_candidates)
        if not result.top_tradeable_candidates and not result.top_quoted_blocked_candidates and not result.top_watchlist_candidates:
            self._print_observe_bucket("top", result.top_candidates)
        print(f"  [next_cycle] {self._observe_next_cycle_hint()}")

    def _observe_next_cycle_hint(self) -> str:
        if settings.observe_use_streams and self.client.is_authenticated():
            return (
                f"stream_flush<={settings.observe_stream_flush_seconds:.2f}s "
                f"reseed={settings.observe_reseed_seconds:.0f}s"
            )
        return f"poll={settings.observe_poll_seconds:.0f}s"

    def _print_observe_theme_summary(self, reason_counts: dict[str, int]) -> None:
        if not reason_counts:
            return
        print("[observe][themes]")
        for name, count in sorted(reason_counts.items(), key=lambda item: (-item[1], item[0]))[:5]:
            print(f"  {name}: {count}")

    def _print_observe_closest_to_passing(
        self,
        *,
        opportunities: list[ResearchCandidate],
        diagnostics: list[dict],
    ) -> None:
        tradeable_candidates = [item for item in opportunities if item.executable]
        if tradeable_candidates:
            return

        quoted_blocked_candidates = [
            item for item in opportunities
            if self._is_sane_quoted_blocked_candidate(item)
        ]
        watchlist_candidates = [item for item in opportunities if item.market_regime == "ask_only_watchlist"]
        if quoted_blocked_candidates or watchlist_candidates:
            print("[observe][closest]")
            ranked = sorted(
                quoted_blocked_candidates + watchlist_candidates,
                key=lambda item: (
                    item.market_regime != "quoted_blocked",
                    -max(item.edge_bps, 0.0),
                    -item.confidence,
                    -item.execution_quality_score,
                ),
            )
            for item in ranked[:3]:
                blockers = []
                if item.market_regime == "quoted_blocked":
                    blockers = self._quoted_blocked_blockers(item)[:3]
                elif item.market_regime == "ask_only_watchlist":
                    blockers = [item.market_regime, f"xq={item.execution_quality_score:.2f}"]
                print(
                    f"  {item.market_ticker} | regime={item.market_regime} "
                    f"side={item.trade_side.upper()} edge={item.edge_bps:+.0f}bps "
                    f"conf={item.confidence:.2f} xq={item.execution_quality_score:.2f} "
                    f"why={','.join(blockers) or 'needs_liquidity'}"
                )
            return

        near_misses = self._top_observe_near_misses(diagnostics, limit=3)
        if not near_misses:
            return
        print("[observe][closest]")
        for row in near_misses:
            print(
                f"  {row.get('ticker')} | reason={row.get('reason')} "
                f"ref={_safe_float(row.get('reference_price')):.3f} "
                f"bid={_safe_float(row.get('yes_bid')):.3f} "
                f"ask={_safe_float(row.get('yes_ask')):.3f} "
                f"spread={_safe_float(row.get('spread')):.3f} "
                f"vol={_safe_float(row.get('volume')):.2f}"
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
            self._print_observe_theme_summary(reason_counts)
        self._print_observe_board(delta)
        tradeable_candidates = [item for item in opportunities if item.executable]
        quoted_blocked_candidates = sorted(
            (item for item in opportunities if self._is_quoted_blocked_candidate(item)),
            key=self._observe_quoted_blocked_rank,
            reverse=True,
        )
        sane_quoted_blocked_candidates = [
            item for item in quoted_blocked_candidates if self._is_sane_quoted_blocked_candidate(item)
        ]
        watchlist_candidates = [item for item in opportunities if item.market_regime == "ask_only_watchlist"]
        quoted_blocker_counts = self._summarize_quoted_blocked_blockers(quoted_blocked_candidates)
        print(
            "[observe][buckets] "
            f"tradeable={len(tradeable_candidates)} "
            f"quoted_blocked={len(quoted_blocked_candidates)} "
            f"sane_quoted_blocked={len(sane_quoted_blocked_candidates)} "
            f"ask_only={len(watchlist_candidates)}"
        )
        if quoted_blocker_counts:
            blocker_summary = ", ".join(
                f"{name}={count}" for name, count in sorted(quoted_blocker_counts.items(), key=lambda row: (-row[1], row[0]))[:6]
            )
            print(f"[observe][quoted_blocked_reasons] {blocker_summary}")
        self._print_observe_closest_to_passing(
            opportunities=opportunities,
            diagnostics=diagnostics,
        )
        if not opportunities:
            print("[observe][signals] no current opportunities passed the research screen")
            near_misses = [row for row in diagnostics if not row.get("accepted")][:5]
            for row in near_misses:
                print(
                    f"  miss {row['ticker']} | reason={row['reason']} "
                    f"ref={row['reference_price']:.3f} bid={row['yes_bid']:.3f} "
                    f"ask={row['yes_ask']:.3f} spread={row['spread']:.3f} vol={row['volume']:.2f}"
                )
            print(f"[observe][next_cycle] {self._observe_next_cycle_hint()}")
            return
        self._print_observe_verbose_bucket("tradeable_now", tradeable_candidates[:5])
        self._print_observe_verbose_bucket("quoted_blocked", sane_quoted_blocked_candidates[:5])
        self._print_observe_verbose_bucket("ask_only_watchlist", watchlist_candidates[:5])
        if not tradeable_candidates and not quoted_blocked_candidates and not watchlist_candidates:
            self._print_observe_verbose_bucket("top", opportunities[:10])
        print(
            f"[observe][summary] cycle={cycle} duration_hint={self._observe_next_cycle_hint()} "
            f"candidates={len(opportunities)} tradeable={len(tradeable_candidates)} "
            f"quoted_blocked={len(quoted_blocked_candidates)} ask_only={len(watchlist_candidates)}"
        )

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

    def _is_quoted_blocked_candidate(self, item: ResearchCandidate) -> bool:
        return (
            item.market_regime != "ask_only_watchlist"
            and not item.executable
            and item.entry_price > 0
        )

    def _is_sane_quoted_blocked_candidate(self, item: ResearchCandidate) -> bool:
        spread_shortfall = max(0.0, item.spread - settings.paper_max_spread)
        return (
            item.entry_price <= settings.observe_quoted_blocked_max_entry_price
            and spread_shortfall <= settings.observe_quoted_blocked_max_spread_shortfall
            and item.bid_support_ratio >= settings.observe_quoted_blocked_min_bid_support_ratio
            and item.exit_bid_size >= settings.observe_quoted_blocked_min_exit_bid_size
        )

    def _quoted_blocked_blockers(self, item: ResearchCandidate) -> list[str]:
        blockers: list[str] = []
        spread_shortfall = max(0.0, item.spread - settings.paper_max_spread)
        if item.entry_price > settings.observe_quoted_blocked_max_entry_price:
            blockers.append("entry_too_high")
        if spread_shortfall > settings.observe_quoted_blocked_max_spread_shortfall:
            blockers.append("spread_too_wide")
        if item.bid_support_ratio < settings.observe_quoted_blocked_min_bid_support_ratio:
            blockers.append("bid_support_too_weak")
        if item.exit_bid_size < settings.observe_quoted_blocked_min_exit_bid_size:
            blockers.append("exit_size_too_small")
        if item.exit_depth_contracts < settings.live_assist_min_depth_contracts:
            blockers.append("exit_depth_too_shallow")
        if item.edge_bps < 0:
            blockers.append("edge_negative")
        return blockers or ["unknown"]

    def _summarize_quoted_blocked_blockers(self, candidates: list[ResearchCandidate]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item in candidates:
            for blocker in self._quoted_blocked_blockers(item):
                counts[blocker] = counts.get(blocker, 0) + 1
        return counts

    def _summarize_diagnostic_reasons(self, diagnostics: list[dict]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for row in diagnostics:
            reason = str(row.get("reason") or "unknown")
            counts[reason] = counts.get(reason, 0) + 1
        return counts

    def _observe_near_miss_score(self, row: dict) -> tuple[float, ...]:
        reference_price = _safe_float(row.get("reference_price"))
        yes_ask = _safe_float(row.get("yes_ask"))
        spread = _safe_float(row.get("spread"))
        volume = _safe_float(row.get("volume"))
        reason = str(row.get("reason") or "")

        entry_reference = yes_ask if yes_ask > 0 else reference_price
        entry_score = 0.0
        if entry_reference > 0:
            entry_score = max(
                0.0,
                1.0 - max(0.0, entry_reference - settings.research_price_floor)
                / max(0.01, settings.observe_ask_only_max_entry_price - settings.research_price_floor),
            )
        spread_score = max(0.0, 1.0 - min(1.0, spread / 0.25))
        volume_score = min(1.0, volume / max(100.0, settings.research_min_volume * 4.0))
        print_score = 1.0 if reference_price > 0 else 0.0
        reason_bonus = 0.0
        if reason == "ask_only_below_quality_bar":
            reason_bonus = 0.20
        elif reason == "quoted_blocked_below_quality_bar":
            reason_bonus = 0.15
        elif reason == "missing_bid_or_ask":
            reason_bonus = 0.05
        elif reason == "below_price_floor":
            reason_bonus = -0.10
        return (
            reason_bonus + (0.45 * entry_score) + (0.25 * spread_score) + (0.20 * volume_score) + (0.10 * print_score),
            -entry_reference if entry_reference > 0 else 0.0,
            volume,
        )

    def _top_observe_near_misses(self, diagnostics: list[dict], *, limit: int = 10) -> list[dict]:
        rejected = [row for row in diagnostics if not row.get("accepted")]
        ranked = sorted(rejected, key=self._observe_near_miss_score, reverse=True)
        return ranked[: max(1, limit)]

    def _observe_quoted_blocked_rank(self, item: ResearchCandidate) -> tuple[float, ...]:
        spread_shortfall = max(0.0, item.spread - settings.paper_max_spread)
        spread_shortfall_score = max(0.0, 1.0 - min(1.0, spread_shortfall / max(settings.paper_max_spread, 0.0001)))
        exit_size_score = min(1.0, item.exit_bid_size / max(settings.live_assist_min_top_book_contracts, 1.0))
        exit_depth_score = min(1.0, item.exit_depth_contracts / max(settings.live_assist_min_depth_contracts, 1.0))
        entry_depth_score = min(1.0, item.entry_depth_contracts / max(settings.live_assist_min_depth_contracts, 1.0))
        positive_edge = max(0.0, item.edge_bps)
        return (
            spread_shortfall_score,
            item.bid_support_ratio,
            exit_size_score,
            exit_depth_score,
            entry_depth_score,
            item.execution_quality_score,
            positive_edge,
            item.confidence,
        )

    def _print_observe_bucket(self, label: str, candidates: list[ResearchCandidate]) -> None:
        if not candidates:
            return
        print(f"  [{label}] top={min(3, len(candidates))}")
        for idx, item in enumerate(candidates[:3], 1):
            spread_shortfall = max(0.0, item.spread - settings.paper_max_spread)
            blockers = ",".join(self._quoted_blocked_blockers(item)[:3]) if label == "quoted_blocked" else ""
            print(
                f"    {idx}. {item.market_ticker} | side={item.trade_side.upper()} "
                f"entry={item.entry_price:.3f} exit={item.exit_price:.3f} "
                f"edge={item.edge_bps:+.0f}bps conf={item.confidence:.2f} "
                f"exec={'yes' if item.executable else 'no'} xq={item.execution_quality_score:.2f} "
                f"bid_support={item.bid_support_ratio:.2f} exit_sz={item.exit_bid_size:.0f} "
                f"spread_shortfall={spread_shortfall:.3f}"
                f"{f' blockers={blockers}' if blockers else ''}"
            )

    def _print_observe_verbose_bucket(self, label: str, candidates: list[ResearchCandidate]) -> None:
        if not candidates:
            return
        print(f"[observe][signals][{label}] top={min(5, len(candidates))}")
        for item in candidates[:5]:
            event_memory = self._observe_memory_snapshot(item.market_ticker, side=item.trade_side)["event"]
            spread_shortfall = max(0.0, item.spread - settings.paper_max_spread)
            blockers = ",".join(self._quoted_blocked_blockers(item)) if label == "quoted_blocked" else ""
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
                f"spread_shortfall={spread_shortfall:.3f} "
                f"ev={item.expected_value_per_contract:+.3f} "
                f"target={item.target_exit_price:.3f} stop={item.stop_loss_price:.3f}"
            )
            if blockers:
                print(f"    blockers: {blockers}")
            print(f"    thesis: {item.thesis}")
            print(f"    execution: {item.execution_notes}")
            print(f"    profit_taking: {item.profit_taking_strategy}")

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
            if not self._observe_candidate_alertworthy(item):
                continue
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

    def _observe_candidate_alertworthy(self, item: ResearchCandidate) -> bool:
        if item.market_regime == "ask_only_watchlist":
            return bool(
                item.edge_bps >= 0.0
                and item.entry_price <= settings.observe_quoted_blocked_max_entry_price
                and item.execution_quality_score >= 0.10
                and item.entry_ask_size >= 10.0
            )
        if self._is_quoted_blocked_candidate(item):
            return bool(
                item.edge_bps >= 0.0
                and self._is_sane_quoted_blocked_candidate(item)
            )
        return True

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
            if not self._observe_candidate_alertworthy(item):
                continue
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
        selected_tickers: set[str] = set()

        def can_add(market: MarketSnapshot) -> bool:
            event_key = self._observe_event_key(market)
            event_memory = summarize_memory_entry(self.observe_memory.payload.get("events", {}).get(event_key))
            event_limit = self._observe_event_limit(event_memory, base_max_per_event=base_max_per_event)
            current = counts_by_event.get(event_key, 0)
            return current < event_limit

        def add_market(market: MarketSnapshot) -> bool:
            if market.market_ticker in selected_tickers:
                return False
            if not can_add(market):
                return False
            event_key = self._observe_event_key(market)
            selected.append(market)
            selected_tickers.add(market.market_ticker)
            counts_by_event[event_key] = counts_by_event.get(event_key, 0) + 1
            return True

        min_quoted_slots = max(0, min(tracked_limit, settings.observe_min_quoted_slots))
        if min_quoted_slots > 0:
            quoted_ranked = [market for market in ranked if market.yes_bid > 0 and market.yes_ask > 0]
            for market in quoted_ranked:
                if add_market(market) and len([m for m in selected if m.yes_bid > 0 and m.yes_ask > 0]) >= min_quoted_slots:
                    break

        min_plain_slots = max(0, min(tracked_limit, settings.observe_min_plain_slots))
        if min_plain_slots > 0:
            plain_ranked = [
                market for market in ranked
                if not str(market.raw_market.get("mve_collection_ticker") or "").strip()
            ]
            for market in plain_ranked:
                if add_market(market) and len([
                    m for m in selected
                    if not str(m.raw_market.get("mve_collection_ticker") or "").strip()
                ]) >= min_plain_slots:
                    break

        near_miss_slots = self._observe_near_miss_slot_target(tracked_limit)
        if near_miss_slots > 0:
            near_miss_quality_by_ticker = {
                market.market_ticker: self._observe_near_miss_quality(market)
                for market in ranked
                if market.market_ticker
            }
            near_miss_ranked = sorted(
                (market for market in ranked if near_miss_quality_by_ticker.get(market.market_ticker, 0.0) > 0),
                key=lambda market: near_miss_quality_by_ticker.get(market.market_ticker, 0.0),
                reverse=True,
            )
            for market in near_miss_ranked:
                if add_market(market) and len(
                    [m for m in selected if near_miss_quality_by_ticker.get(m.market_ticker, 0.0) > 0]
                ) >= near_miss_slots:
                    break

        for market in ranked:
            add_market(market)
            if len(selected) >= tracked_limit:
                break

        if len(selected) < tracked_limit:
            for market in ranked:
                if market.market_ticker in selected_tickers:
                    continue
                selected.append(market)
                selected_tickers.add(market.market_ticker)
                if len(selected) >= tracked_limit:
                    break

        if not selected:
            return snapshots[:tracked_limit]
        return selected

    def _probe_observe_seed_orderbooks(self, snapshots: list[MarketSnapshot]) -> list[MarketSnapshot]:
        if not self.client.is_authenticated():
            return snapshots
        probe_count = max(0, settings.observe_seed_orderbook_probe_count)
        if probe_count <= 0 or not snapshots:
            return snapshots

        ranked = sorted(snapshots, key=self._observe_market_score, reverse=True)
        snapshot_map = {market.market_ticker: market for market in snapshots if market.market_ticker}
        probe_targets = self._observe_seed_probe_targets(ranked, probe_count=probe_count)
        probed = 0
        for market in probe_targets:
            if not market.market_ticker:
                continue
            try:
                orderbook = self.client.get_market_orderbook(market.market_ticker)
            except httpx.HTTPError:
                continue
            summary = summarize_orderbook(orderbook)
            market.raw_market["seed_orderbook_summary"] = summary
            market.best_yes_bid_size = _safe_float(summary.get("best_yes_bid_size"))
            market.best_no_bid = _safe_float(summary.get("best_no_bid"))
            market.best_no_bid_size = _safe_float(summary.get("best_no_bid_size"))
            market.implied_yes_ask = _safe_float(summary.get("implied_yes_ask"))
            market.implied_no_ask = _safe_float(summary.get("implied_no_ask"))
            market.implied_yes_ask_size = _safe_float(summary.get("implied_yes_ask_size"))
            market.yes_depth_contracts = _safe_float(summary.get("yes_depth_contracts"))
            market.no_depth_contracts = _safe_float(summary.get("no_depth_contracts"))
            market.book_tradeable = bool(summary.get("tradeable"))
            best_yes_bid = _safe_float(summary.get("best_yes_bid"))
            implied_yes_ask = _safe_float(summary.get("implied_yes_ask"))
            if best_yes_bid > 0:
                market.yes_bid = best_yes_bid
            if implied_yes_ask > 0:
                market.yes_ask = implied_yes_ask
            snapshot_map[market.market_ticker] = market
            probed += 1

        if settings.observe_verbose_logs:
            quoted_after_probe = sum(1 for market in snapshot_map.values() if market.yes_bid > 0 and market.yes_ask > 0)
            print(
                f"[observe][seed_probe] probed={probed} "
                f"quoted_after_probe={quoted_after_probe}"
            )
        return list(snapshot_map.values())

    def _observe_seed_probe_targets(
        self,
        ranked: list[MarketSnapshot],
        *,
        probe_count: int,
    ) -> list[MarketSnapshot]:
        if probe_count <= 0 or not ranked:
            return []

        selected: list[MarketSnapshot] = []
        selected_tickers: set[str] = set()

        def add_market(market: MarketSnapshot) -> None:
            if not market.market_ticker or market.market_ticker in selected_tickers:
                return
            selected.append(market)
            selected_tickers.add(market.market_ticker)

        top_quota = max(1, probe_count // 4)
        plain_quota = max(1, probe_count // 2)

        for market in ranked[: top_quota * 2]:
            add_market(market)
            if len(selected) >= top_quota:
                break

        plain_ranked = [
            market for market in ranked
            if self._observe_plain_market_quality(market) >= 0.75
        ]
        for market in plain_ranked[: plain_quota * 3]:
            add_market(market)
            if len(selected) >= (top_quota + plain_quota):
                break

        if len(selected) < probe_count:
            remaining = probe_count - len(selected)
            if remaining > 0:
                step = max(1, len(ranked) // max(1, remaining))
                for index in range(0, len(ranked), step):
                    add_market(ranked[index])
                    if len(selected) >= probe_count:
                        break

        if len(selected) < probe_count:
            for market in ranked:
                add_market(market)
                if len(selected) >= probe_count:
                    break

        return selected[:probe_count]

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
        diagnostics: list[dict],
    ) -> tuple[list[MarketSnapshot], list[ResearchCandidate], list[dict]]:
        if not self.client.is_authenticated():
            return snapshots, opportunities, diagnostics
        enrich_top_n = max(0, settings.observe_orderbook_enrich_top_n)
        if enrich_top_n <= 0 or not opportunities:
            return snapshots, opportunities, diagnostics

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
        blocker_quality = self._observe_market_blocker_quality(market)
        quality_bar_bias = self._observe_market_quality_bar_bias(market)
        near_miss_bias = self._observe_market_near_miss_bias(market)
        simple_title = self._observe_title_quality(market)
        plain_market_quality = self._observe_plain_market_quality(market)
        collection_quality = self._observe_collection_quality(market)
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
            blocker_quality,
            quality_bar_bias,
            near_miss_bias,
            plain_market_quality,
            collection_quality,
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

    def _recent_observe_blocker_weights(self) -> dict[str, float]:
        if self._observe_blocker_weights_cache is not None:
            return self._observe_blocker_weights_cache
        path = settings.observe_blocker_log_file
        if not path.exists():
            self._observe_blocker_weights_cache = {}
            return self._observe_blocker_weights_cache

        rows: list[dict] = []
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        except OSError:
            self._observe_blocker_weights_cache = {}
            return self._observe_blocker_weights_cache

        recent = rows[-max(1, settings.observe_blocker_memory_limit) :]
        counts: dict[str, int] = {}
        for row in recent:
            blockers = row.get("quoted_blocked_blockers") or {}
            if not isinstance(blockers, dict):
                continue
            for name, value in blockers.items():
                try:
                    counts[str(name)] = counts.get(str(name), 0) + int(value)
                except (TypeError, ValueError):
                    continue

        total = sum(counts.values())
        if total <= 0:
            self._observe_blocker_weights_cache = {}
            return self._observe_blocker_weights_cache
        self._observe_blocker_weights_cache = {name: count / total for name, count in counts.items()}
        return self._observe_blocker_weights_cache

    def _recent_observe_reason_counts(self) -> dict[str, int]:
        if self._observe_reason_counts_cache is not None:
            return self._observe_reason_counts_cache
        path = settings.observe_blocker_log_file
        if not path.exists():
            self._observe_reason_counts_cache = {}
            return self._observe_reason_counts_cache

        rows: list[dict] = []
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        except OSError:
            self._observe_reason_counts_cache = {}
            return self._observe_reason_counts_cache

        recent = rows[-max(1, settings.observe_blocker_memory_limit) :]
        counts: dict[str, int] = {}
        for row in recent:
            reasons = row.get("screen_reason_counts") or {}
            if not isinstance(reasons, dict):
                continue
            for name, value in reasons.items():
                try:
                    counts[str(name)] = counts.get(str(name), 0) + int(value)
                except (TypeError, ValueError):
                    continue
        self._observe_reason_counts_cache = counts
        return self._observe_reason_counts_cache

    def _recent_observe_near_miss_biases(self) -> dict[str, dict[str, float]]:
        if self._observe_near_miss_bias_cache is not None:
            return self._observe_near_miss_bias_cache

        near_path = settings.observe_near_miss_log_file
        run_path = settings.observe_log_file
        if not near_path.exists():
            self._observe_near_miss_bias_cache = {"markets": {}, "events": {}}
            return self._observe_near_miss_bias_cache

        near_rows = self._load_recent_jsonl_rows(
            near_path,
            limit=max(1, settings.observe_blocker_memory_limit),
        )
        run_rows = self._load_recent_jsonl_rows(
            run_path,
            limit=max(1, settings.observe_blocker_memory_limit),
        )
        if not near_rows:
            self._observe_near_miss_bias_cache = {"markets": {}, "events": {}}
            return self._observe_near_miss_bias_cache

        near_stats: dict[str, dict[str, float | str]] = {}
        family_stats: dict[str, dict[str, object]] = {}
        for row in near_rows:
            recorded_at = self._parse_iso_datetime(str(row.get("recorded_at") or ""))
            for miss in row.get("near_misses") or []:
                if not isinstance(miss, dict):
                    continue
                ticker = str(miss.get("ticker") or "").strip()
                if not ticker:
                    continue
                event_key = self.observe_memory.event_key_for_ticker(ticker)
                entry = near_stats.setdefault(
                    ticker,
                    {
                        "event_key": event_key,
                        "count": 0.0,
                        "best_ask": 99.0,
                        "best_spread": 99.0,
                        "best_volume": 0.0,
                        "first_seen": recorded_at.isoformat() if recorded_at else "",
                        "last_seen": recorded_at.isoformat() if recorded_at else "",
                    },
                )
                entry["count"] = float(entry.get("count", 0.0) or 0.0) + 1.0
                entry["best_ask"] = min(
                    float(entry.get("best_ask", 99.0) or 99.0),
                    _safe_float(miss.get("yes_ask")),
                )
                entry["best_spread"] = min(
                    float(entry.get("best_spread", 99.0) or 99.0),
                    _safe_float(miss.get("spread")),
                )
                entry["best_volume"] = max(
                    float(entry.get("best_volume", 0.0) or 0.0),
                    _safe_float(miss.get("volume")),
                )
                if recorded_at:
                    first_seen = self._parse_iso_datetime(str(entry.get("first_seen") or ""))
                    last_seen = self._parse_iso_datetime(str(entry.get("last_seen") or ""))
                    if first_seen is None or recorded_at < first_seen:
                        entry["first_seen"] = recorded_at.isoformat()
                    if last_seen is None or recorded_at > last_seen:
                        entry["last_seen"] = recorded_at.isoformat()

                family_entry = family_stats.setdefault(
                    event_key,
                    {
                        "count": 0.0,
                        "tickers": set(),
                        "best_ask": 99.0,
                        "best_spread": 99.0,
                        "best_volume": 0.0,
                    },
                )
                family_entry["count"] = float(family_entry.get("count", 0.0) or 0.0) + 1.0
                tickers = family_entry.get("tickers")
                if isinstance(tickers, set):
                    tickers.add(ticker)
                family_entry["best_ask"] = min(
                    float(family_entry.get("best_ask", 99.0) or 99.0),
                    _safe_float(miss.get("yes_ask")),
                )
                family_entry["best_spread"] = min(
                    float(family_entry.get("best_spread", 99.0) or 99.0),
                    _safe_float(miss.get("spread")),
                )
                family_entry["best_volume"] = max(
                    float(family_entry.get("best_volume", 0.0) or 0.0),
                    _safe_float(miss.get("volume")),
                )

        accepted_times: dict[str, datetime] = {}
        for row in run_rows:
            recorded_at = self._parse_iso_datetime(str(row.get("recorded_at") or ""))
            if recorded_at is None:
                continue
            for bucket in (
                "top_tradeable_candidates",
                "top_quoted_blocked_candidates",
                "top_watchlist_candidates",
                "top_candidates",
            ):
                for candidate in row.get(bucket) or []:
                    if not isinstance(candidate, dict):
                        continue
                    ticker = str(candidate.get("market_ticker") or "").strip()
                    if not ticker:
                        continue
                    prior = accepted_times.get(ticker)
                    if prior is None or recorded_at < prior:
                        accepted_times[ticker] = recorded_at

        market_biases: dict[str, float] = {}
        accepted_families: dict[str, int] = {}
        now = datetime.now(timezone.utc)
        for ticker, stats in near_stats.items():
            event_key = str(stats.get("event_key") or self.observe_memory.event_key_for_ticker(ticker))
            count = float(stats.get("count", 0.0) or 0.0)
            best_ask = float(stats.get("best_ask", 99.0) or 99.0)
            best_spread = float(stats.get("best_spread", 99.0) or 99.0)
            best_volume = float(stats.get("best_volume", 0.0) or 0.0)
            first_seen = self._parse_iso_datetime(str(stats.get("first_seen") or ""))
            last_seen = self._parse_iso_datetime(str(stats.get("last_seen") or ""))
            accepted_at = accepted_times.get(ticker)

            recurrence_bonus = 0.06 * min(3.0, max(0.0, count - 1.0))
            entry_bonus = 0.0
            if 0.0 < best_ask <= settings.observe_ask_only_max_entry_price:
                entry_bonus = 0.12 * (
                    1.0
                    - max(0.0, best_ask - settings.research_price_floor)
                    / max(0.01, settings.observe_ask_only_max_entry_price - settings.research_price_floor)
                )
            spread_bonus = 0.0
            if 0.0 < best_spread <= settings.observe_quoted_blocked_max_spread_shortfall:
                spread_bonus = 0.10 * (
                    1.0
                    - (best_spread / max(0.01, settings.observe_quoted_blocked_max_spread_shortfall))
                )
            volume_bonus = 0.05 * min(1.0, best_volume / max(100.0, settings.research_min_volume * 2.0))

            bias = recurrence_bonus + entry_bonus + spread_bonus + volume_bonus
            if accepted_at and first_seen and accepted_at >= first_seen:
                minutes_to_accept = max(0.0, (accepted_at - first_seen).total_seconds() / 60.0)
                speed_bonus = 1.0 - min(1.0, minutes_to_accept / 240.0)
                bias += 0.20 + (0.10 * speed_bonus)
            elif last_seen:
                stale_minutes = max(0.0, (now - last_seen).total_seconds() / 60.0)
                if count >= 3.0 and stale_minutes >= 60.0:
                    bias -= 0.06 * min(1.0, stale_minutes / 240.0)
                if best_ask > settings.observe_ask_only_max_entry_price:
                    bias -= 0.05
                if best_spread > max(
                    settings.observe_quoted_blocked_max_spread_shortfall,
                    settings.paper_max_spread,
                ):
                    bias -= 0.05

            clamped = max(-0.25, min(0.30, bias))
            if abs(clamped) < 0.01:
                continue
            market_biases[ticker] = round(clamped, 4)
        for ticker in accepted_times:
            event_key = self.observe_memory.event_key_for_ticker(ticker)
            accepted_families[event_key] = accepted_families.get(event_key, 0) + 1

        family_memory = self._load_observe_near_miss_family_memory()
        event_biases: dict[str, float] = {}
        for event_key, stats in family_stats.items():
            count = float(stats.get("count", 0.0) or 0.0)
            tickers = stats.get("tickers")
            ticker_count = len(tickers) if isinstance(tickers, set) else 0
            best_ask = float(stats.get("best_ask", 99.0) or 99.0)
            best_spread = float(stats.get("best_spread", 99.0) or 99.0)
            best_volume = float(stats.get("best_volume", 0.0) or 0.0)
            accepted_count = int(accepted_families.get(event_key, 0) or 0)
            memory_entry = family_memory.get("families", {}).get(event_key, {})

            low_price_bonus = 0.12 * self._observe_plausible_near_miss_price_score(
                price=best_ask,
                volume=best_volume,
                graduation_score=float(memory_entry.get("graduation_score", 0.0) or 0.0),
            )
            spread_bonus = 0.0
            if 0.0 < best_spread <= settings.observe_quoted_blocked_max_spread_shortfall:
                spread_bonus = 0.10 * (
                    1.0
                    - (best_spread / max(0.01, settings.observe_quoted_blocked_max_spread_shortfall))
                )
            volume_bonus = 0.05 * min(1.0, best_volume / max(100.0, settings.research_min_volume * 2.0))
            recurrence_bonus = 0.05 * min(1.0, count / 4.0)
            breadth_bonus = 0.04 * min(1.0, ticker_count / 3.0)
            acceptance_bonus = 0.06 * min(1.0, accepted_count / 2.0)
            memory_bonus = 0.0
            if memory_entry:
                memory_confidence = self._observe_family_memory_confidence(memory_entry)
                repeat_bonus = self._observe_family_repeat_bonus(memory_entry)
                memory_bonus += (
                    0.06
                    * memory_confidence
                    * max(-1.0, min(1.0, float(memory_entry.get("quality_score", 0.0) or 0.0)))
                )
                memory_bonus += (
                    0.04
                    * memory_confidence
                    * max(-1.0, min(1.0, float(memory_entry.get("graduation_score", 0.0) or 0.0)))
                )
                memory_bonus += 0.04 * memory_confidence * self._observe_recent_family_momentum(memory_entry)
                memory_bonus += repeat_bonus
            family_bias = (
                low_price_bonus
                + spread_bonus
                + volume_bonus
                + recurrence_bonus
                + breadth_bonus
                + acceptance_bonus
                + memory_bonus
            )

            if best_ask > settings.observe_ask_only_max_entry_price:
                family_bias -= 0.05
            if best_spread > max(settings.observe_quoted_blocked_max_spread_shortfall, settings.paper_max_spread):
                family_bias -= 0.05

            clamped = max(-0.25, min(0.30, family_bias))
            if abs(clamped) < 0.01:
                continue
            event_biases[event_key] = round(clamped, 4)

        self._observe_near_miss_bias_cache = {
            "markets": market_biases,
            "events": event_biases,
        }
        return self._observe_near_miss_bias_cache

    def _load_observe_near_miss_family_memory(self) -> dict:
        if self._observe_near_miss_family_memory_cache is not None:
            return self._observe_near_miss_family_memory_cache
        payload = load_json_file(
            str(settings.observe_near_miss_family_memory_file),
            default={"updated_at": "", "families": {}},
        )
        if not isinstance(payload, dict):
            payload = {"updated_at": "", "families": {}}
        payload.setdefault("families", {})
        self._observe_near_miss_family_memory_cache = payload
        return payload

    def _observe_plausible_near_miss_price_score(
        self,
        *,
        price: float,
        volume: float,
        graduation_score: float = 0.0,
    ) -> float:
        if price <= 0 or price > settings.observe_ask_only_max_entry_price:
            return 0.0
        base_score = 1.0 - max(
            0.0,
            price - settings.research_price_floor,
        ) / max(0.01, settings.observe_ask_only_max_entry_price - settings.research_price_floor)
        micro_floor = min(settings.research_price_floor, 0.02)
        if price >= micro_floor:
            return max(0.0, min(1.0, base_score))

        micro_ratio = price / max(0.0001, micro_floor)
        volume_support = min(1.0, volume / max(500.0, settings.research_min_volume * 5.0))
        credibility = max(volume_support, max(0.0, min(1.0, graduation_score)))
        dampener = max(0.15, (0.35 * micro_ratio) + (0.65 * credibility))
        return max(0.0, min(1.0, base_score * dampener))

    def _observe_family_near_miss_quality(
        self,
        *,
        best_ask: float,
        best_spread: float,
        best_volume: float,
        breadth_count: int,
        graduation_score: float,
    ) -> float:
        low_price_score = self._observe_plausible_near_miss_price_score(
            price=best_ask,
            volume=best_volume,
            graduation_score=graduation_score,
        )
        spread_score = 0.0
        if 0.0 < best_spread <= settings.observe_quoted_blocked_max_spread_shortfall:
            spread_score = 1.0 - (
                best_spread / max(0.01, settings.observe_quoted_blocked_max_spread_shortfall)
            )
        volume_score = min(1.0, best_volume / max(100.0, settings.research_min_volume * 2.0))
        breadth_score = min(1.0, breadth_count / 3.0)
        raw_quality_score = (
            (0.40 * low_price_score)
            + (0.25 * spread_score)
            + (0.20 * volume_score)
            + (0.15 * breadth_score)
        )
        plausibility_factor = 0.35 + (0.65 * low_price_score)
        return max(0.0, min(1.0, raw_quality_score * plausibility_factor))

    def _observe_recent_family_momentum(self, entry: dict | None) -> float:
        payload = entry or {}
        momentum = float(payload.get("momentum_score", 0.0) or 0.0)
        updated_at = self._parse_iso_datetime(str(payload.get("updated_at") or ""))
        if updated_at is None:
            return momentum
        age_hours = max(0.0, (datetime.now(timezone.utc) - updated_at).total_seconds() / 3600.0)
        decay = max(0.20, 1.0 - min(0.80, age_hours / 24.0))
        return max(-1.0, min(1.0, momentum * decay))

    def _observe_family_memory_confidence(self, entry: dict | None) -> float:
        payload = entry or {}
        misses = int(payload.get("misses", 0) or 0)
        graduations = int(payload.get("graduations", 0) or 0)
        best_volume = float(payload.get("best_volume", 0.0) or 0.0)
        volume_confidence = min(1.0, best_volume / max(250.0, settings.research_min_volume * 2.5))
        if graduations > 0:
            return 1.0
        if misses <= 1:
            return max(0.10, 0.10 + (0.25 * volume_confidence))
        if misses == 2:
            return max(0.35, 0.35 + (0.30 * volume_confidence))
        if misses == 3:
            return max(0.60, 0.60 + (0.20 * volume_confidence))
        return 1.0

    def _observe_family_repeat_bonus(self, entry: dict | None) -> float:
        payload = entry or {}
        misses = int(payload.get("misses", 0) or 0)
        if misses <= 1:
            return 0.0
        if misses == 2:
            return 0.04
        if misses == 3:
            return 0.07
        return 0.10

    def _update_observe_near_miss_family_memory(self, near_misses: list[dict]) -> None:
        payload = self._load_observe_near_miss_family_memory()
        families = payload.setdefault("families", {})
        now = datetime.now(timezone.utc).isoformat()
        for miss in near_misses:
            ticker = str(miss.get("ticker") or "").strip()
            if not ticker:
                continue
            event_key = self.observe_memory.event_key_for_ticker(ticker)
            entry = dict(families.get(event_key) or {})
            misses = int(entry.get("misses", 0) or 0) + 1
            best_ask = min(
                float(entry.get("best_ask", 99.0) or 99.0),
                _safe_float(miss.get("yes_ask")),
            )
            best_spread = min(
                float(entry.get("best_spread", 99.0) or 99.0),
                _safe_float(miss.get("spread")),
            )
            best_volume = max(
                float(entry.get("best_volume", 0.0) or 0.0),
                _safe_float(miss.get("volume")),
            )
            best_tickers = set(entry.get("best_tickers") or [])
            if best_ask <= settings.observe_ask_only_max_entry_price and best_spread <= max(
                settings.observe_quoted_blocked_max_spread_shortfall,
                settings.paper_max_spread,
            ):
                best_tickers.add(ticker)
            graduations = int(entry.get("graduations", 0) or 0)
            graduation_score = (graduations / misses) if misses > 0 else 0.0
            quality_score = self._observe_family_near_miss_quality(
                best_ask=best_ask,
                best_spread=best_spread,
                best_volume=best_volume,
                breadth_count=len(best_tickers),
                graduation_score=graduation_score,
            )
            previous_quality_score = float(entry.get("quality_score", quality_score) or quality_score)
            previous_momentum_score = float(entry.get("momentum_score", 0.0) or 0.0)
            quality_delta = quality_score - previous_quality_score
            momentum_score = max(-1.0, min(1.0, (0.60 * previous_momentum_score) + (1.80 * quality_delta)))
            families[event_key] = {
                "misses": misses,
                "graduations": graduations,
                "best_ask": round(best_ask, 4),
                "best_spread": round(best_spread, 4),
                "best_volume": round(best_volume, 2),
                "best_tickers": sorted(best_tickers),
                "quality_score": round(max(0.0, min(1.0, quality_score)), 4),
                "graduation_score": round(max(0.0, min(1.0, graduation_score)), 4),
                "momentum_score": round(momentum_score, 4),
                "updated_at": now,
            }
        payload["updated_at"] = now
        self._observe_near_miss_family_memory_cache = payload
        atomic_write_json(str(settings.observe_near_miss_family_memory_file), payload)

    def _record_observe_family_graduations(self, candidates: list[ResearchCandidate]) -> None:
        if not candidates:
            return
        payload = self._load_observe_near_miss_family_memory()
        families = payload.setdefault("families", {})
        now = datetime.now(timezone.utc).isoformat()
        updated = False
        for candidate in candidates:
            event_key = self.observe_memory.event_key_for_ticker(candidate.market_ticker)
            entry = dict(families.get(event_key) or {})
            misses = int(entry.get("misses", 0) or 0)
            graduations = int(entry.get("graduations", 0) or 0) + 1
            quality_score = float(entry.get("quality_score", 0.0) or 0.0)
            graduation_score = (graduations / max(1, misses)) if misses > 0 else 1.0
            momentum_score = float(entry.get("momentum_score", 0.0) or 0.0)
            entry.update(
                {
                    "misses": misses,
                    "graduations": graduations,
                    "best_ask": round(
                        min(
                            float(entry.get("best_ask", 99.0) or 99.0),
                            float(candidate.entry_price or 99.0),
                        ),
                        4,
                    ),
                    "best_spread": round(
                        min(
                            float(entry.get("best_spread", 99.0) or 99.0),
                            max(0.0, float(candidate.entry_price or 0.0) - float(candidate.exit_price or 0.0)),
                        ),
                        4,
                    ),
                    "best_volume": round(
                        max(
                            float(entry.get("best_volume", 0.0) or 0.0),
                            float(candidate.volume or 0.0),
                        ),
                        2,
                    ),
                    "quality_score": round(max(0.0, min(1.0, quality_score)), 4),
                    "graduation_score": round(max(0.0, min(1.0, graduation_score)), 4),
                    "momentum_score": round(max(-1.0, min(1.0, (0.70 * momentum_score) + 0.15)), 4),
                    "updated_at": now,
                }
            )
            families[event_key] = entry
            updated = True
        if updated:
            payload["updated_at"] = now
            self._observe_near_miss_family_memory_cache = payload
            atomic_write_json(str(settings.observe_near_miss_family_memory_file), payload)

    def _load_recent_jsonl_rows(self, path, *, limit: int) -> list[dict]:
        rows: list[dict] = []
        if not path.exists():
            return rows
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        except OSError:
            return []
        return rows[-max(1, limit) :]

    def _parse_iso_datetime(self, value: str) -> datetime | None:
        if not value:
            return None
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None

    def _observe_market_near_miss_bias(self, market: MarketSnapshot) -> float:
        biases = self._recent_observe_near_miss_biases()
        market_bias = float(biases.get("markets", {}).get(market.market_ticker, 0.0) or 0.0)
        event_bias = float(biases.get("events", {}).get(self._observe_event_key(market), 0.0) or 0.0)
        combined = 0.5 + market_bias + (0.5 * event_bias)
        return max(0.0, min(1.0, combined))

    def _observe_market_blocker_quality(self, market: MarketSnapshot) -> float:
        weights = self._recent_observe_blocker_weights()
        if not weights:
            return 0.5

        penalty = 0.0
        penalty_weight = 0.0

        entry_reference = market.yes_ask if market.yes_ask > 0 else market.last_price
        if entry_reference > 0 and "entry_too_high" in weights:
            entry_shortfall = max(0.0, entry_reference - settings.observe_quoted_blocked_max_entry_price)
            entry_penalty = min(1.0, entry_shortfall / max(0.20, settings.observe_quoted_blocked_max_entry_price))
            penalty += weights["entry_too_high"] * entry_penalty
            penalty_weight += weights["entry_too_high"]

        if market.yes_bid > 0 and market.yes_ask > 0:
            spread_shortfall = max(0.0, (market.yes_ask - market.yes_bid) - settings.paper_max_spread)
            if "spread_too_wide" in weights:
                spread_penalty = min(1.0, spread_shortfall / max(0.10, settings.observe_quoted_blocked_max_spread_shortfall))
                penalty += weights["spread_too_wide"] * spread_penalty
                penalty_weight += weights["spread_too_wide"]
            if "bid_support_too_weak" in weights:
                bid_support = market.yes_bid / max(market.yes_ask, 0.01)
                bid_penalty = max(
                    0.0,
                    (settings.observe_quoted_blocked_min_bid_support_ratio - bid_support)
                    / max(0.01, settings.observe_quoted_blocked_min_bid_support_ratio),
                )
                penalty += weights["bid_support_too_weak"] * min(1.0, bid_penalty)
                penalty_weight += weights["bid_support_too_weak"]

        if "exit_size_too_small" in weights and market.best_yes_bid_size > 0:
            exit_size_penalty = max(
                0.0,
                (settings.observe_quoted_blocked_min_exit_bid_size - market.best_yes_bid_size)
                / max(1.0, settings.observe_quoted_blocked_min_exit_bid_size),
            )
            penalty += weights["exit_size_too_small"] * min(1.0, exit_size_penalty)
            penalty_weight += weights["exit_size_too_small"]

        if "exit_depth_too_shallow" in weights and market.yes_depth_contracts > 0:
            exit_depth_penalty = max(
                0.0,
                (settings.live_assist_min_depth_contracts - market.yes_depth_contracts)
                / max(1.0, settings.live_assist_min_depth_contracts),
            )
            penalty += weights["exit_depth_too_shallow"] * min(1.0, exit_depth_penalty)
            penalty_weight += weights["exit_depth_too_shallow"]

        if penalty_weight <= 0:
            return 0.5
        return max(0.0, min(1.0, 1.0 - (penalty / penalty_weight)))

    def _observe_market_quality_bar_bias(self, market: MarketSnapshot) -> float:
        counts = self._recent_observe_reason_counts()
        if not counts:
            return 0.5

        ask_only_bad = counts.get("ask_only_below_quality_bar", 0)
        ask_only_good = counts.get("accepted_yes_watchlist", 0)
        quoted_bad = counts.get("quoted_blocked_below_quality_bar", 0)
        quoted_good = counts.get("accepted_yes_quoted_blocked", 0) + counts.get("accepted_no_quoted_blocked", 0)

        ask_pressure = ask_only_bad / max(1, ask_only_bad + ask_only_good)
        quoted_pressure = quoted_bad / max(1, quoted_bad + quoted_good)

        quoted_market = market.yes_bid > 0 and market.yes_ask > 0
        entry_reference = market.yes_ask if market.yes_ask > 0 else market.last_price
        spread = max(0.0, market.yes_ask - market.yes_bid) if quoted_market else 0.0

        score = 0.5
        if ask_pressure >= 0.8:
            score += 0.2 if quoted_market else -0.2

        if quoted_market:
            if quoted_pressure >= 0.6:
                if entry_reference > settings.observe_quoted_blocked_max_entry_price:
                    score -= 0.15
                if spread > settings.paper_max_spread:
                    score -= 0.15
            else:
                if 0 < entry_reference <= settings.observe_quoted_blocked_max_entry_price:
                    score += 0.10
                if spread <= settings.paper_max_spread:
                    score += 0.10
            if quoted_good > 0:
                if 0 < entry_reference <= settings.observe_quoted_blocked_max_entry_price:
                    score += 0.05
                if spread <= max(settings.paper_max_spread, settings.observe_quoted_blocked_max_spread_shortfall):
                    score += 0.05
        else:
            if ask_only_good > 0 and ask_pressure < 0.98:
                if 0 < entry_reference <= settings.observe_ask_only_max_entry_price:
                    score += 0.08
                if market.volume >= max(25.0, settings.research_min_volume * 0.5):
                    score += 0.05
                if market.last_price > 0:
                    score += 0.05

        return max(0.0, min(1.0, score))

    def _observe_near_miss_slot_target(self, tracked_limit: int) -> int:
        counts = self._recent_observe_reason_counts()
        if not counts:
            return 0
        ask_only_bad = counts.get("ask_only_below_quality_bar", 0)
        ask_only_good = counts.get("accepted_yes_watchlist", 0)
        if ask_only_bad <= 0:
            return 0
        ask_pressure = ask_only_bad / max(1, ask_only_bad + ask_only_good)
        if ask_pressure < 0.75:
            return 0
        return max(0, min(tracked_limit, settings.observe_near_miss_slots))

    def _observe_near_miss_quality(self, market: MarketSnapshot) -> float:
        if market.yes_bid > 0:
            return 0.0
        entry_price = market.yes_ask if market.yes_ask > 0 else market.last_price
        if entry_price <= 0:
            return 0.0
        if entry_price > settings.observe_ask_only_max_entry_price:
            return 0.0
        reference_price = market.last_price if market.last_price > 0 else entry_price
        spread = abs(entry_price - reference_price)
        spread_score = max(0.0, 1.0 - min(1.0, spread / 0.20))
        family_entry = self._load_observe_near_miss_family_memory().get("families", {}).get(
            self._observe_event_key(market),
            {},
        )
        family_confidence = self._observe_family_memory_confidence(family_entry)
        family_repeat_bonus = self._observe_family_repeat_bonus(family_entry)
        graduation_score = float(family_entry.get("graduation_score", 0.0) or 0.0)
        family_quality_score = float(family_entry.get("quality_score", 0.0) or 0.0)
        family_momentum_score = self._observe_recent_family_momentum(family_entry)
        entry_score = self._observe_plausible_near_miss_price_score(
            price=entry_price,
            volume=market.volume,
            graduation_score=graduation_score,
        )
        volume_score = min(1.0, market.volume / max(100.0, settings.research_min_volume * 4.0))
        open_interest_score = min(1.0, market.open_interest / 500.0)
        print_score = 1.0 if market.last_price > 0 else 0.0
        family_score = max(
            0.0,
            min(
                1.0,
                family_confidence
                * (
                    (0.65 * family_quality_score)
                    + (0.20 * graduation_score)
                    + (0.15 * max(0.0, family_momentum_score))
                )
                + family_repeat_bonus,
            ),
        )
        return (
            (0.30 * entry_score)
            + (0.30 * spread_score)
            + (0.20 * volume_score)
            + (0.10 * open_interest_score)
            + (0.05 * print_score)
            + (0.05 * family_score)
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

    def _observe_collection_quality(self, market: MarketSnapshot) -> float:
        collection_ticker = str(market.raw_market.get("mve_collection_ticker") or "").strip()
        if not collection_ticker:
            return 1.0
        return max(0.0, 1.0 - max(0.0, settings.observe_collection_penalty))

    def _observe_plain_market_quality(self, market: MarketSnapshot) -> float:
        ticker = str(market.market_ticker or "").strip().upper()
        collection_ticker = str(market.raw_market.get("mve_collection_ticker") or "").strip()
        if not collection_ticker and not ticker.startswith("KXMVE"):
            return 1.0
        if not collection_ticker:
            return 0.6
        return 0.0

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
                micro = row.get("microstructure") or {}
                kelly = row.get("kelly") or {}
                print(
                    f"  entry_open {row['ticker']} | price={row.get('price', 0):.3f} "
                    f"contracts={row.get('contracts', 0)} total_cost={row.get('total_cost', 0):.2f} "
                    f"tox={_safe_float(micro.get('toxicity_score')):.2f} "
                    f"kelly={_safe_float(kelly.get('capped_fraction')):.4f}"
                )
            else:
                extra = ""
                if "cooldown_until" in row:
                    extra = f" cooldown_until={row['cooldown_until']}"
                if "cash" in row and "total_cost" in row:
                    extra = f" cash={row['cash']:.2f} need={row['total_cost']:.2f}"
                blockers = []
                for section in ("profitability", "microstructure"):
                    blockers.extend((row.get(section) or {}).get("blockers") or [])
                if blockers:
                    extra = f"{extra} blockers={','.join(str(item) for item in blockers[:4])}"
                print(f"  entry_skip {row['ticker']} | reason={row.get('reason','unknown')}{extra}")

        cooldowns = self.paper_portfolio.active_cooldowns(cycle)
        print(
            f"[paper][state] cash={state.cash:.2f} realized={state.realized_pnl:.2f} "
            f"open_positions={len(state.positions)} cooldowns={cooldowns}"
        )

    def _record_observe_result(self, result: ObserveResult) -> None:
        readiness = self._latest_readiness_annotation()
        append_jsonl(
            str(settings.observe_log_file),
            {
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                "cycle": result.cycle,
                "scanned_count": result.scanned_count,
                "candidate_count": result.candidate_count,
                "warm_count": result.warm_count,
                "quoted_count": result.quoted_count,
                "tradeable_count": result.tradeable_count,
                "quoted_blocked_count": result.quoted_blocked_count,
                "sane_quoted_blocked_count": result.sane_quoted_blocked_count,
                "ask_only_watchlist_count": result.ask_only_watchlist_count,
                "quoted_blocked_blockers": result.quoted_blocked_blockers,
                "screen_reason_counts": result.screen_reason_counts,
                "duration_seconds": round(result.duration_seconds, 3),
                "top_candidates": [candidate.model_dump() for candidate in result.top_candidates],
                "top_tradeable_candidates": [candidate.model_dump() for candidate in result.top_tradeable_candidates],
                "top_quoted_blocked_candidates": [
                    candidate.model_dump() for candidate in result.top_quoted_blocked_candidates
                ],
                "top_watchlist_candidates": [candidate.model_dump() for candidate in result.top_watchlist_candidates],
                "live_readiness": readiness,
            },
        )
        append_jsonl(
            str(settings.observe_blocker_log_file),
            {
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                "cycle": result.cycle,
                "scanned_count": result.scanned_count,
                "quoted_count": result.quoted_count,
                "tradeable_count": result.tradeable_count,
                "quoted_blocked_count": result.quoted_blocked_count,
                "sane_quoted_blocked_count": result.sane_quoted_blocked_count,
                "ask_only_watchlist_count": result.ask_only_watchlist_count,
                "quoted_blocked_blockers": result.quoted_blocked_blockers,
                "screen_reason_counts": result.screen_reason_counts,
                "live_readiness": readiness,
            },
        )

    def _record_observe_near_misses(self, *, cycle: int, diagnostics: list[dict]) -> None:
        near_misses = self._top_observe_near_misses(diagnostics)
        self._update_observe_near_miss_family_memory(near_misses)
        append_jsonl(
            str(settings.observe_near_miss_log_file),
            {
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                "cycle": cycle,
                "near_misses": near_misses,
                "reason_counts": self._summarize_diagnostic_reasons(diagnostics),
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

    def _latest_readiness_annotation(self) -> dict[str, object]:
        path = settings.operator_dashboard_event_log_file
        if not path.exists():
            return {
                "known": False,
                "queue_suppressed": False,
                "blockers": [],
                "reconcile_mismatch_count": 0,
            }
        latest: dict[str, object] | None = None
        try:
            with path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if str(row.get("section") or "") != "readiness":
                        continue
                    latest = row
        except OSError:
            return {
                "known": False,
                "queue_suppressed": False,
                "blockers": [],
                "reconcile_mismatch_count": 0,
            }
        if latest is None:
            return {
                "known": False,
                "queue_suppressed": False,
                "blockers": [],
                "reconcile_mismatch_count": 0,
            }
        blockers = list(latest.get("blockers") or [])
        return {
            "known": True,
            "recorded_at": str(latest.get("recorded_at") or ""),
            "ready_for_live_trading": bool(latest.get("ready_for_live_trading")),
            "risk_ok": bool(latest.get("risk_ok")),
            "kill_switch_enabled": bool(latest.get("kill_switch_enabled")),
            "queue_suppressed": bool(blockers),
            "blockers": blockers,
            "reconcile_mismatch_count": int(latest.get("reconcile_mismatch_count") or 0),
        }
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
                "entry_attempts": result.entry_attempts[:25],
                "entry_skip_reason_counts": _count_entry_skip_reasons(result.entry_attempts),
            },
        )

    def _record_calibration_journal(self, *, result: PaperResult) -> None:
        for attempt in result.entry_attempts[:50]:
            candidate = attempt.get("candidate") or {}
            if not candidate:
                continue
            append_jsonl(
                str(settings.calibration_journal_file),
                {
                    "recorded_at": datetime.now(timezone.utc).isoformat(),
                    "mode": "paper",
                    "cycle": result.cycle,
                    "ticker": attempt.get("ticker"),
                    "action": attempt.get("action"),
                    "decision_reason": attempt.get("reason"),
                    "side": candidate.get("trade_side"),
                    "entry_price": attempt.get("price") or candidate.get("entry_price"),
                    "exit_price": attempt.get("exit_price") or candidate.get("exit_price"),
                    "market_probability": candidate.get("entry_price"),
                    "model_probability": candidate.get("side_probability") or candidate.get("inferred_true_probability"),
                    "confidence": candidate.get("confidence"),
                    "edge_bps": candidate.get("edge_bps"),
                    "expected_value_per_contract": candidate.get("expected_value_per_contract"),
                    "profitability": attempt.get("profitability") or {},
                    "microstructure": attempt.get("microstructure") or {},
                    "kelly": attempt.get("kelly") or {},
                },
            )


def _safe_float(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _count_entry_skip_reasons(entry_attempts: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for attempt in entry_attempts:
        if str(attempt.get("action") or "") == "open":
            key = "opened"
        else:
            key = str(attempt.get("reason") or "unknown")
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))
