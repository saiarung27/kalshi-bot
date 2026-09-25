from __future__ import annotations

from typing import Iterable, Literal

from kalshi_bot.config import settings
from kalshi_bot.models import MarketSnapshot, ResearchCandidate


class ResearchScreenStrategy:
    def find(self, markets: Iterable[MarketSnapshot]) -> list[ResearchCandidate]:
        return self.analyze(markets)[0]

    def analyze(
        self,
        markets: Iterable[MarketSnapshot],
        *,
        allow_ask_only: bool = False,
    ) -> tuple[list[ResearchCandidate], list[dict]]:
        results: list[ResearchCandidate] = []
        diagnostics: list[dict] = []
        blacklist_patterns = [p.strip() for p in settings.paper_market_blacklist.split(",") if p.strip()]

        for market in markets:
            # Market blacklist filtering
            if blacklist_patterns and any(pattern in market.market_ticker for pattern in blacklist_patterns):
                diagnostics.append(self._diagnostic(market, market.last_price, accepted=False, reason="blacklisted"))
                continue

            reference_price = market.last_price
            if reference_price <= 0 and market.yes_bid > 0 and market.yes_ask > 0:
                reference_price = (market.yes_bid + market.yes_ask) / 2.0

            if market.volume < settings.research_min_volume:
                diagnostics.append(self._diagnostic(market, reference_price, accepted=False, reason="below_min_volume"))
                continue
            if reference_price < settings.research_price_floor:
                diagnostics.append(self._diagnostic(market, reference_price, accepted=False, reason="below_price_floor"))
                continue
            if reference_price > settings.research_price_ceiling:
                diagnostics.append(self._diagnostic(market, reference_price, accepted=False, reason="above_price_ceiling"))
                continue

            spread = max(0.0, market.yes_ask - market.yes_bid) if market.yes_bid > 0 and market.yes_ask > 0 else 0.0
            confidence = self._infer_confidence(
                spread=max(spread, 0.03) if market.yes_bid <= 0 or market.yes_ask <= 0 else spread,
                volume=market.volume,
                reference_price=reference_price,
            )
            inferred_yes_probability = self._infer_true_probability(
                reference_price=reference_price,
                yes_bid=market.yes_bid,
                yes_ask=market.yes_ask,
                volume=market.volume,
            )

            if market.yes_bid <= 0 or market.yes_ask <= 0:
                if allow_ask_only and self._eligible_ask_only_watchlist(market, reference_price):
                    inferred_yes_probability = self._infer_ask_only_true_probability(
                        reference_price=reference_price,
                        yes_ask=market.yes_ask,
                        volume=market.volume,
                    )
                    candidate = self._build_watchlist_candidate(
                        market=market,
                        reference_price=reference_price,
                        spread=max(0.03, abs(market.yes_ask - reference_price)),
                        inferred_yes_probability=inferred_yes_probability,
                        confidence=confidence * 0.6,
                    )
                    if not self._allow_ask_only_candidate(candidate):
                        diagnostics.append(
                            self._diagnostic(
                                market,
                                reference_price,
                                accepted=False,
                                reason="ask_only_below_quality_bar",
                            )
                        )
                        continue
                    results.append(candidate)
                    diagnostics.append(
                        self._diagnostic(
                            market,
                            reference_price,
                            accepted=True,
                            reason=f"accepted_{candidate.trade_side}_watchlist",
                        )
                    )
                    continue
                diagnostics.append(self._diagnostic(market, reference_price, accepted=False, reason="missing_bid_or_ask"))
                continue

            if market.yes_ask > settings.paper_max_entry_price:
                if allow_ask_only:
                    candidate = self._build_quoted_blocked_candidate(
                        market=market,
                        reference_price=reference_price,
                        spread=spread,
                        inferred_yes_probability=inferred_yes_probability,
                        confidence=confidence * 0.9,
                        blocked_reason="above_max_entry_price",
                    )
                    if not self._allow_quoted_blocked_candidate(candidate):
                        diagnostics.append(
                            self._diagnostic(
                                market,
                                reference_price,
                                accepted=False,
                                reason="quoted_blocked_below_quality_bar",
                            )
                        )
                        continue
                    results.append(candidate)
                    diagnostics.append(
                        self._diagnostic(
                            market,
                            reference_price,
                            accepted=True,
                            reason=f"accepted_{candidate.trade_side}_quoted_blocked",
                        )
                    )
                    continue
                diagnostics.append(self._diagnostic(market, reference_price, accepted=False, reason="above_max_entry_price"))
                continue
            if spread > (settings.paper_max_spread + 1e-9):
                if allow_ask_only:
                    candidate = self._build_quoted_blocked_candidate(
                        market=market,
                        reference_price=reference_price,
                        spread=spread,
                        inferred_yes_probability=inferred_yes_probability,
                        confidence=confidence * 0.85,
                        blocked_reason="spread_too_wide",
                    )
                    if not self._allow_quoted_blocked_candidate(candidate):
                        diagnostics.append(
                            self._diagnostic(
                                market,
                                reference_price,
                                accepted=False,
                                reason="quoted_blocked_below_quality_bar",
                            )
                        )
                        continue
                    results.append(candidate)
                    diagnostics.append(
                        self._diagnostic(
                            market,
                            reference_price,
                            accepted=True,
                            reason=f"accepted_{candidate.trade_side}_quoted_blocked",
                        )
                    )
                    continue
                diagnostics.append(self._diagnostic(market, reference_price, accepted=False, reason="spread_too_wide"))
                continue

            candidate = self._build_two_sided_candidate(
                market=market,
                reference_price=reference_price,
                spread=spread,
                inferred_yes_probability=inferred_yes_probability,
                confidence=confidence,
            )
            if candidate.edge_bps < settings.research_min_edge_bps:
                diagnostics.append(self._diagnostic(market, reference_price, accepted=False, reason="below_min_edge"))
                continue
            results.append(candidate)
            diagnostics.append(
                self._diagnostic(
                    market,
                    reference_price,
                    accepted=True,
                    reason=f"accepted_{candidate.trade_side}",
                )
            )

        results.sort(key=self._candidate_rank, reverse=True)
        diagnostics.sort(key=lambda row: (not row["accepted"], row["reason"], row["ticker"]))
        return results, diagnostics

    def _build_watchlist_candidate(
        self,
        *,
        market: MarketSnapshot,
        reference_price: float,
        spread: float,
        inferred_yes_probability: float,
        confidence: float,
    ) -> ResearchCandidate:
        side = "yes"
        entry_price = market.yes_ask
        side_probability = inferred_yes_probability
        edge_bps = (side_probability - entry_price) * 10000.0
        expected_value_per_contract = side_probability - entry_price
        target_exit_price = min(0.99, max(entry_price, side_probability + 0.01))
        stop_loss_price = max(0.01, entry_price - max(0.025, spread))
        execution_metrics = self._execution_metrics(
            market=market,
            side=side,
            reference_price=reference_price,
            spread=spread,
            executable=False,
        )
        return self._candidate(
            market=market,
            strategy="observe_watchlist",
            market_regime="ask_only_watchlist",
            trade_side=side,
            thesis=(
                "Observe-only watchlist candidate: one-sided ask with recent prints or volume. "
                "Track for a real two-sided book before any execution logic."
            ),
            spread=spread,
            yes_probability=inferred_yes_probability,
            side_probability=side_probability,
            confidence=confidence,
            edge_bps=edge_bps,
            expected_value_per_contract=expected_value_per_contract,
            entry_price=entry_price,
            exit_price=market.yes_bid,
            target_exit_price=target_exit_price,
            stop_loss_price=stop_loss_price,
            execution_metrics=execution_metrics,
            profit_taking_strategy=(
                "observe only: wait for same-side bid support or repeat prints near value; "
                "if execution were enabled, scale out into target and exit if the book deteriorates"
            ),
        )

    def _build_two_sided_candidate(
        self,
        *,
        market: MarketSnapshot,
        reference_price: float,
        spread: float,
        inferred_yes_probability: float,
        confidence: float,
    ) -> ResearchCandidate:
        yes_candidate = self._build_side_candidate(
            market=market,
            side="yes",
            reference_price=reference_price,
            spread=spread,
            inferred_yes_probability=inferred_yes_probability,
            confidence=confidence,
        )
        no_candidate = self._build_side_candidate(
            market=market,
            side="no",
            reference_price=reference_price,
            spread=spread,
            inferred_yes_probability=inferred_yes_probability,
            confidence=confidence,
        )
        return max(
            (yes_candidate, no_candidate),
            key=self._candidate_side_rank,
        )

    def _build_quoted_blocked_candidate(
        self,
        *,
        market: MarketSnapshot,
        reference_price: float,
        spread: float,
        inferred_yes_probability: float,
        confidence: float,
        blocked_reason: str,
    ) -> ResearchCandidate:
        yes_candidate = self._build_blocked_side_candidate(
            market=market,
            side="yes",
            reference_price=reference_price,
            spread=spread,
            inferred_yes_probability=inferred_yes_probability,
            confidence=confidence,
            blocked_reason=blocked_reason,
        )
        no_candidate = self._build_blocked_side_candidate(
            market=market,
            side="no",
            reference_price=reference_price,
            spread=spread,
            inferred_yes_probability=inferred_yes_probability,
            confidence=confidence,
            blocked_reason=blocked_reason,
        )
        return max((yes_candidate, no_candidate), key=self._candidate_side_rank)

    def _candidate_side_rank(self, item: ResearchCandidate) -> tuple[float, ...]:
        return (
            float(item.edge_bps >= settings.research_min_edge_bps),
            item.edge_bps,
            float(item.executable),
            item.bid_support_ratio,
            item.execution_quality_score,
            item.confidence,
            -item.spread,
        )

    def _candidate_rank(self, item: ResearchCandidate) -> tuple[float, ...]:
        exit_size_score = min(1.0, item.exit_bid_size / max(settings.live_assist_min_top_book_contracts, 1.0))
        exit_depth_score = min(1.0, item.exit_depth_contracts / max(settings.live_assist_min_depth_contracts, 1.0))
        entry_size_score = min(1.0, item.entry_ask_size / max(settings.live_assist_min_top_book_contracts, 1.0))
        entry_depth_score = min(1.0, item.entry_depth_contracts / max(settings.live_assist_min_depth_contracts, 1.0))
        watchlist_penalty = 1.0 if item.market_regime == "ask_only_watchlist" else 0.0
        positive_edge = max(0.0, item.edge_bps)
        negative_edge_penalty = min(400.0, max(0.0, -item.edge_bps))
        entry_price_band = max(0.01, settings.research_price_ceiling - settings.research_price_floor)
        entry_affordability = 1.0 - min(
            1.0,
            max(0.0, item.entry_price - settings.research_price_floor) / entry_price_band,
        )
        watchlist_quality = 0.0
        if item.market_regime == "ask_only_watchlist":
            watchlist_quality = (
                (0.45 * entry_affordability)
                + (0.30 * min(1.0, positive_edge / 100.0))
                + (0.15 * item.confidence)
                + (0.10 * min(1.0, item.entry_ask_size / max(settings.live_assist_min_top_book_contracts, 1.0)))
            )
        return (
            float(item.executable),
            item.bid_support_ratio,
            exit_size_score,
            exit_depth_score,
            item.execution_quality_score,
            watchlist_quality,
            positive_edge,
            -negative_edge_penalty,
            item.confidence,
            -watchlist_penalty,
            -item.spread,
            entry_size_score,
            entry_depth_score,
            item.volume,
        )

    def _build_side_candidate(
        self,
        *,
        market: MarketSnapshot,
        side: Literal["yes", "no"],
        reference_price: float,
        spread: float,
        inferred_yes_probability: float,
        confidence: float,
    ) -> ResearchCandidate:
        price_view = self._price_view(market, side=side)
        side_probability = inferred_yes_probability if side == "yes" else (1.0 - inferred_yes_probability)
        edge_bps = (side_probability - price_view["entry_price"]) * 10000.0
        expected_value_per_contract = side_probability - price_view["entry_price"]
        target_buffer = 0.015
        target_exit_price = min(0.99, max(price_view["entry_price"], side_probability + target_buffer))
        stop_loss_price = max(0.01, price_view["entry_price"] - max(0.03, spread))
        execution_metrics = self._execution_metrics(
            market=market,
            side=side,
            reference_price=reference_price,
            spread=spread,
            executable=True,
        )
        thesis = (
            f"Portable research candidate on the {side.upper()} side: active market with usable price, "
            "volume, and enough structure for deeper execution analysis."
        )
        profit_taking_strategy = (
            f"take profits by selling {side.upper()} into strength near inferred {side.upper()} value or at target exit; "
            "cut if the side-adjusted price breaks below the stop band"
        )
        return self._candidate(
            market=market,
            strategy="research_screen",
            market_regime=f"two_sided_{side}",
            trade_side=side,
            thesis=thesis,
            spread=spread,
            yes_probability=inferred_yes_probability,
            side_probability=side_probability,
            confidence=confidence,
            edge_bps=edge_bps,
            expected_value_per_contract=expected_value_per_contract,
            entry_price=price_view["entry_price"],
            exit_price=price_view["exit_price"],
            target_exit_price=target_exit_price,
            stop_loss_price=stop_loss_price,
            execution_metrics=execution_metrics,
            profit_taking_strategy=profit_taking_strategy,
        )

    def _build_blocked_side_candidate(
        self,
        *,
        market: MarketSnapshot,
        side: Literal["yes", "no"],
        reference_price: float,
        spread: float,
        inferred_yes_probability: float,
        confidence: float,
        blocked_reason: str,
    ) -> ResearchCandidate:
        price_view = self._price_view(market, side=side)
        side_probability = inferred_yes_probability if side == "yes" else (1.0 - inferred_yes_probability)
        edge_bps = (side_probability - price_view["entry_price"]) * 10000.0
        expected_value_per_contract = side_probability - price_view["entry_price"]
        target_exit_price = min(0.99, max(price_view["entry_price"], side_probability + 0.01))
        stop_loss_price = max(0.01, price_view["entry_price"] - max(0.03, spread))
        execution_metrics = self._execution_metrics(
            market=market,
            side=side,
            reference_price=reference_price,
            spread=spread,
            executable=False,
        )
        thesis = (
            f"Observe-only quoted candidate on the {side.upper()} side: the market has a two-sided quote, "
            f"but it is currently blocked for execution by {blocked_reason.replace('_', ' ')}."
        )
        profit_taking_strategy = (
            f"observe only: wait for {side.upper()} entry quality and exit structure to improve before enabling any trade path"
        )
        return self._candidate(
            market=market,
            strategy="observe_quoted_blocked",
            market_regime=f"quoted_blocked_{side}",
            trade_side=side,
            thesis=thesis,
            spread=spread,
            yes_probability=inferred_yes_probability,
            side_probability=side_probability,
            confidence=confidence,
            edge_bps=edge_bps,
            expected_value_per_contract=expected_value_per_contract,
            entry_price=price_view["entry_price"],
            exit_price=price_view["exit_price"],
            target_exit_price=target_exit_price,
            stop_loss_price=stop_loss_price,
            execution_metrics=execution_metrics,
            profit_taking_strategy=profit_taking_strategy,
        )

    def _candidate(
        self,
        *,
        market: MarketSnapshot,
        strategy: str,
        market_regime: str,
        trade_side: Literal["yes", "no"],
        thesis: str,
        spread: float,
        yes_probability: float,
        side_probability: float,
        confidence: float,
        edge_bps: float,
        expected_value_per_contract: float,
        entry_price: float,
        exit_price: float,
        target_exit_price: float,
        stop_loss_price: float,
        execution_metrics: dict[str, float | bool | str],
        profit_taking_strategy: str,
    ) -> ResearchCandidate:
        return ResearchCandidate(
            market_ticker=market.market_ticker,
            title=market.title,
            strategy=strategy,
            market_regime=market_regime,
            trade_side=trade_side,
            thesis=thesis,
            last_price=market.last_price,
            yes_bid=market.yes_bid,
            yes_ask=market.yes_ask,
            volume=market.volume,
            spread=spread,
            inferred_true_probability=round(yes_probability, 4),
            side_probability=round(side_probability, 4),
            confidence=round(confidence, 3),
            edge_bps=round(edge_bps, 1),
            expected_value_per_contract=round(expected_value_per_contract, 4),
            entry_price=round(entry_price, 4),
            exit_price=round(exit_price, 4),
            target_exit_price=round(target_exit_price, 4),
            stop_loss_price=round(stop_loss_price, 4),
            executable=bool(execution_metrics["executable"]),
            execution_quality_score=float(execution_metrics["execution_quality_score"]),
            liquidity_score=float(execution_metrics["liquidity_score"]),
            exit_feasibility_score=float(execution_metrics["exit_feasibility_score"]),
            bid_support_ratio=float(execution_metrics["bid_support_ratio"]),
            entry_ask_size=float(execution_metrics["entry_ask_size"]),
            exit_bid_size=float(execution_metrics["exit_bid_size"]),
            entry_depth_contracts=float(execution_metrics["entry_depth_contracts"]),
            exit_depth_contracts=float(execution_metrics["exit_depth_contracts"]),
            best_yes_bid_size=float(execution_metrics["best_yes_bid_size"]),
            implied_yes_ask_size=float(execution_metrics["implied_yes_ask_size"]),
            yes_depth_contracts=float(execution_metrics["yes_depth_contracts"]),
            no_depth_contracts=float(execution_metrics["no_depth_contracts"]),
            execution_notes=str(execution_metrics["execution_notes"]),
            profit_taking_strategy=profit_taking_strategy,
        )

    def _diagnostic(self, market: MarketSnapshot, reference_price: float, *, accepted: bool, reason: str) -> dict:
        return {
            "ticker": market.market_ticker,
            "title": market.title,
            "accepted": accepted,
            "reason": reason,
            "reference_price": round(reference_price, 4),
            "yes_bid": round(market.yes_bid, 4),
            "yes_ask": round(market.yes_ask, 4),
            "spread": round(max(0.0, market.yes_ask - market.yes_bid), 4),
            "volume": round(market.volume, 2),
            "status": market.status,
        }

    def _infer_true_probability(
        self,
        *,
        reference_price: float,
        yes_bid: float,
        yes_ask: float,
        volume: float,
    ) -> float:
        midpoint = reference_price
        if yes_bid > 0 and yes_ask > 0:
            midpoint = (yes_bid + yes_ask) / 2.0
        volume_bonus = min(0.015, max(0.0, volume / 100000.0))
        ask_improvement = max(0.0, yes_ask - midpoint) * 0.35
        inferred = midpoint + ask_improvement + volume_bonus
        return min(0.99, max(0.01, inferred))

    def _infer_confidence(self, *, spread: float, volume: float, reference_price: float) -> float:
        spread_score = max(0.0, 1.0 - min(1.0, spread / max(settings.paper_max_spread, 0.0001)))
        volume_score = min(1.0, volume / 1000.0)
        price_score = 1.0 - min(1.0, abs(reference_price - 0.5) / 0.5)
        return (0.55 * spread_score) + (0.30 * volume_score) + (0.15 * price_score)

    def _eligible_ask_only_watchlist(self, market: MarketSnapshot, reference_price: float) -> bool:
        if market.yes_ask <= 0:
            return False
        if market.yes_ask < settings.research_price_floor or market.yes_ask > settings.research_price_ceiling:
            return False
        return reference_price > 0 or market.volume > 0 or market.open_interest > 0

    def _allow_ask_only_candidate(self, candidate: ResearchCandidate) -> bool:
        return bool(
            candidate.entry_price <= settings.observe_ask_only_max_entry_price
            and candidate.edge_bps >= settings.observe_ask_only_min_edge_bps
            and candidate.execution_quality_score >= settings.observe_ask_only_min_execution_quality
            and candidate.entry_ask_size >= settings.observe_ask_only_min_entry_size
        )

    def _allow_quoted_blocked_candidate(self, candidate: ResearchCandidate) -> bool:
        spread_shortfall = max(0.0, candidate.spread - settings.paper_max_spread)
        return bool(
            candidate.entry_price <= settings.observe_quoted_blocked_max_entry_price
            and candidate.edge_bps >= settings.observe_quoted_blocked_min_edge_bps
            and candidate.execution_quality_score >= settings.observe_quoted_blocked_min_execution_quality
            and spread_shortfall <= settings.observe_quoted_blocked_max_spread_shortfall
            and candidate.bid_support_ratio >= settings.observe_quoted_blocked_min_bid_support_ratio
            and candidate.exit_bid_size >= settings.observe_quoted_blocked_min_exit_bid_size
        )

    def _infer_ask_only_true_probability(
        self,
        *,
        reference_price: float,
        yes_ask: float,
        volume: float,
    ) -> float:
        anchor = reference_price if reference_price > 0 else yes_ask
        volume_bonus = min(0.01, max(0.0, volume / 200000.0))
        discount = min(0.02, yes_ask * 0.04)
        inferred = max(anchor, yes_ask - discount) + volume_bonus
        return min(0.99, max(0.01, inferred))

    def _price_view(self, market: MarketSnapshot, *, side: Literal["yes", "no"]) -> dict[str, float]:
        implied_no_ask = market.implied_no_ask if market.implied_no_ask > 0 else (1.0 - market.yes_bid if market.yes_bid > 0 else 0.0)
        best_no_bid = market.best_no_bid if market.best_no_bid > 0 else (1.0 - market.yes_ask if market.yes_ask > 0 else 0.0)
        if side == "yes":
            return {
                "entry_price": market.yes_ask if market.yes_ask > 0 else market.implied_yes_ask,
                "exit_price": market.yes_bid,
            }
        return {
            "entry_price": implied_no_ask,
            "exit_price": best_no_bid,
        }

    def _execution_metrics(
        self,
        *,
        market: MarketSnapshot,
        side: Literal["yes", "no"],
        reference_price: float,
        spread: float,
        executable: bool,
    ) -> dict[str, float | bool | str]:
        if side == "yes":
            entry_price = market.yes_ask if market.yes_ask > 0 else max(reference_price, 0.01)
            exit_price = market.yes_bid
            entry_ask_size = market.implied_yes_ask_size
            exit_bid_size = market.best_yes_bid_size
            entry_depth_contracts = market.no_depth_contracts
            exit_depth_contracts = market.yes_depth_contracts
            side_reference = reference_price
        else:
            implied_no_ask = market.implied_no_ask if market.implied_no_ask > 0 else (1.0 - market.yes_bid if market.yes_bid > 0 else 0.0)
            best_no_bid = market.best_no_bid if market.best_no_bid > 0 else (1.0 - market.yes_ask if market.yes_ask > 0 else 0.0)
            entry_price = implied_no_ask if implied_no_ask > 0 else max(1.0 - reference_price, 0.01)
            exit_price = best_no_bid
            entry_ask_size = market.best_yes_bid_size
            exit_bid_size = market.best_no_bid_size
            entry_depth_contracts = market.yes_depth_contracts
            exit_depth_contracts = market.no_depth_contracts
            side_reference = 1.0 - reference_price if reference_price > 0 else 0.0

        bid_support_ratio = 0.0
        if exit_price > 0 and entry_price > 0:
            bid_support_ratio = min(1.0, exit_price / entry_price)

        spread_anchor = max(settings.paper_max_spread * 1.5, 0.05)
        spread_score = max(0.0, 1.0 - min(1.0, spread / spread_anchor)) if executable else 0.0
        volume_score = min(1.0, market.volume / 2000.0)
        open_interest_score = min(1.0, market.open_interest / 1000.0)
        top_size_score = min(1.0, exit_bid_size / max(settings.live_assist_min_top_book_contracts, 1.0))
        ask_size_score = min(1.0, entry_ask_size / max(settings.live_assist_min_top_book_contracts, 1.0))
        depth_score = min(1.0, entry_depth_contracts / max(settings.live_assist_min_depth_contracts, 1.0))
        exit_depth_score = min(1.0, exit_depth_contracts / max(settings.live_assist_min_depth_contracts, 1.0))
        trade_print_score = 0.0
        if side_reference > 0 and entry_price > 0:
            trade_print_score = max(0.0, 1.0 - min(1.0, abs(side_reference - entry_price) / 0.08))

        liquidity_score = (
            (0.20 * bid_support_ratio)
            + (0.20 * spread_score)
            + (0.15 * volume_score)
            + (0.10 * open_interest_score)
            + (0.15 * top_size_score)
            + (0.10 * ask_size_score)
            + (0.10 * depth_score)
        )
        exit_feasibility_score = (
            (0.25 * bid_support_ratio)
            + (0.15 * spread_score)
            + (0.20 * trade_print_score)
            + (0.10 * volume_score)
            + (0.15 * depth_score)
            + (0.15 * exit_depth_score)
        )
        execution_quality_score = (0.55 * liquidity_score) + (0.45 * exit_feasibility_score)
        executable_now = bool(
            executable
            and entry_price > 0
            and exit_price > 0
            and bid_support_ratio >= settings.observe_execution_min_bid_ratio
            and execution_quality_score >= settings.observe_execution_min_score
        )
        notes = self._execution_notes(
            side=side,
            executable=executable,
            bid_support_ratio=bid_support_ratio,
            spread=spread,
            execution_quality_score=execution_quality_score,
            entry_ask_size=entry_ask_size,
            exit_bid_size=exit_bid_size,
        )
        return {
            "executable": executable_now,
            "execution_quality_score": round(execution_quality_score, 3),
            "liquidity_score": round(liquidity_score, 3),
            "exit_feasibility_score": round(exit_feasibility_score, 3),
            "bid_support_ratio": round(bid_support_ratio, 3),
            "entry_ask_size": round(entry_ask_size, 2),
            "exit_bid_size": round(exit_bid_size, 2),
            "entry_depth_contracts": round(entry_depth_contracts, 2),
            "exit_depth_contracts": round(exit_depth_contracts, 2),
            "best_yes_bid_size": round(market.best_yes_bid_size, 2),
            "implied_yes_ask_size": round(market.implied_yes_ask_size, 2),
            "yes_depth_contracts": round(market.yes_depth_contracts, 2),
            "no_depth_contracts": round(market.no_depth_contracts, 2),
            "execution_notes": notes,
        }

    def _execution_notes(
        self,
        *,
        side: Literal["yes", "no"],
        executable: bool,
        bid_support_ratio: float,
        spread: float,
        execution_quality_score: float,
        entry_ask_size: float,
        exit_bid_size: float,
    ) -> str:
        prefix = f"{side}_side"
        if not executable:
            return f"{prefix}:watchlist_only"
        if entry_ask_size <= 0:
            return f"{prefix}:missing_entry_liquidity"
        if exit_bid_size <= 0:
            return f"{prefix}:missing_exit_bid"
        if bid_support_ratio < settings.observe_execution_min_bid_ratio:
            return f"{prefix}:weak_exit_bid_support"
        if spread > settings.paper_max_spread:
            return f"{prefix}:spread_above_entry_limit"
        if execution_quality_score < settings.observe_execution_min_score:
            return f"{prefix}:thin_liquidity_or_poor_exitability"
        return f"{prefix}:two_sided_book_with_exit_support"
