from __future__ import annotations

from datetime import datetime, timezone

from kalshi_bot.config import settings
from kalshi_bot.microstructure import assess_candidate_microstructure, kelly_sizing
from kalshi_bot.models import MarketSnapshot, PaperPosition, PaperState, PaperTrade, ResearchCandidate
from kalshi_bot.utils.persistence import append_jsonl, atomic_write_json, load_json_file


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class PaperPortfolio:
    def __init__(self) -> None:
        self.state_path = str(settings.paper_state_file)
        self.trades_path = str(settings.paper_trades_file)
        self.state = self._load_state()

    def _load_state(self) -> PaperState:
        payload = load_json_file(self.state_path, default=None)
        if payload:
            return PaperState.model_validate(payload)
        state = PaperState(cash=settings.paper_starting_cash, updated_at=utc_now_iso())
        atomic_write_json(self.state_path, state.model_dump())
        return state

    def snapshot(self) -> PaperState:
        return self.state

    def sync_marks(self, market_map: dict[str, MarketSnapshot], cycle: int) -> None:
        updated_positions: list[PaperPosition] = []
        for position in self.state.positions:
            market = market_map.get(position.market_ticker)
            if market is None:
                updated_positions.append(position)
                continue
            mark = _mark_price(market, fallback=position.current_price or position.entry_price)
            current_value = round(position.contracts * mark, 2)
            unrealized_pnl = round(current_value - position.entry_cost, 2)
            updated_positions.append(
                position.model_copy(
                    update={
                        "current_price": mark,
                        "current_value": current_value,
                        "unrealized_pnl": unrealized_pnl,
                        "updated_at": utc_now_iso(),
                    }
                )
            )
        self.state = self.state.model_copy(
            update={"positions": updated_positions, "last_cycle": cycle, "updated_at": utc_now_iso()}
        )
        self._save()

    def open_positions_count(self) -> int:
        return len(self.state.positions)

    def has_position(self, market_ticker: str) -> bool:
        return any(position.market_ticker == market_ticker for position in self.state.positions)

    def is_in_cooldown(self, market_ticker: str, cycle: int) -> bool:
        return int(self.state.cooldowns.get(market_ticker, 0) or 0) >= cycle

    def active_cooldowns(self, cycle: int) -> dict[str, int]:
        return {
            ticker: until_cycle
            for ticker, until_cycle in self.state.cooldowns.items()
            if int(until_cycle or 0) >= cycle
        }

    def inspect_entry_decision(self, candidate: ResearchCandidate, market: MarketSnapshot, cycle: int) -> dict:
        if self.has_position(candidate.market_ticker):
            return {"allowed": False, "reason": "already_open_position"}
        if self.is_in_cooldown(candidate.market_ticker, cycle):
            return {
                "allowed": False,
                "reason": "cooldown_active",
                "cooldown_until": int(self.state.cooldowns.get(candidate.market_ticker, 0) or 0),
            }
        if self.open_positions_count() >= settings.paper_max_open_positions:
            return {
                "allowed": False,
                "reason": "max_open_positions_reached",
                "open_positions": self.open_positions_count(),
            }

        price = _entry_price(market)
        exit_price = _exit_price(market, fallback=price)
        entry_size = _entry_size(candidate, market)
        profitability = _profitability_check(candidate, entry_price=price, exit_price=exit_price)
        microstructure = assess_candidate_microstructure(candidate, market, mode="paper")
        kelly = kelly_sizing(
            candidate,
            entry_price=price,
            bankroll=self.equity(),
            max_cash=settings.paper_allocation_per_trade,
        )
        if settings.paper_realistic_execution:
            if entry_size < settings.paper_min_top_book_contracts:
                return {
                    "allowed": False,
                    "reason": "entry_size_too_small",
                    "entry_size": round(entry_size, 2),
                    "min_entry_size": settings.paper_min_top_book_contracts,
                    "profitability": profitability,
                    "microstructure": microstructure,
                    "kelly": kelly,
                }
            if not profitability["ok"]:
                return {
                    "allowed": False,
                    "reason": "profitability_gate",
                    "profitability": profitability,
                    "microstructure": microstructure,
                    "kelly": kelly,
                }
            if not microstructure["ok"]:
                return {
                    "allowed": False,
                    "reason": "microstructure_gate",
                    "profitability": profitability,
                    "microstructure": microstructure,
                    "kelly": kelly,
                }
        allocation_cash = settings.paper_allocation_per_trade
        if settings.paper_kelly_sizing_enabled:
            if float(kelly.get("raw_fraction") or 0.0) <= 0:
                return {
                    "allowed": False,
                    "reason": "kelly_size_zero",
                    "price": price,
                    "profitability": profitability,
                    "microstructure": microstructure,
                    "kelly": kelly,
                }
            allocation_cash = max(price, min(settings.paper_allocation_per_trade, float(kelly.get("cash") or 0.0)))
        contracts = _contracts_for_cash(allocation_cash, price)
        if settings.paper_realistic_execution:
            contracts = min(contracts, int(entry_size))
        if contracts <= 0:
            return {"allowed": False, "reason": "contracts_zero", "price": price, "entry_size": round(entry_size, 2)}

        notional = round(contracts * price, 2)
        fee = _fee(notional, contracts=contracts)
        total_cost = round(notional + fee, 2)
        if total_cost > self.state.cash:
            all_in_per_contract = price * (1 + settings.paper_fee_bps / 10000.0)
            contracts = _contracts_for_cash(self.state.cash, all_in_per_contract)
            if settings.paper_realistic_execution:
                contracts = min(contracts, int(entry_size))
            notional = round(contracts * price, 2)
            fee = _fee(notional, contracts=contracts)
            total_cost = round(notional + fee, 2)
        if contracts <= 0 or notional <= 0 or total_cost > self.state.cash:
            return {
                "allowed": False,
                "reason": "insufficient_cash",
                "price": price,
                "cash": round(self.state.cash, 2),
                "total_cost": total_cost,
            }

        return {
            "allowed": True,
            "reason": "eligible",
            "price": price,
            "contracts": contracts,
            "notional": notional,
            "fee": fee,
            "total_cost": total_cost,
            "entry_size": round(entry_size, 2),
            "exit_price": round(exit_price, 4),
            "profitability": profitability,
            "microstructure": microstructure,
            "kelly": kelly,
        }

    def inspect_exit_decisions(self, market_map: dict[str, MarketSnapshot], cycle: int) -> list[dict]:
        decisions: list[dict] = []
        for position in self.state.positions:
            market = market_map.get(position.market_ticker)
            if market is None:
                decisions.append(
                    {
                        "ticker": position.market_ticker,
                        "action": "hold",
                        "reason": "market_missing",
                    }
                )
                continue

            exit_price = _exit_price(market, fallback=position.current_price or position.entry_price)
            gross_pnl_pct = (exit_price - position.entry_price) / max(position.entry_price, 0.01)
            hold_cycles = max(0, cycle - position.entry_cycle)
            action = "hold"
            reason = "within_thresholds"
            if gross_pnl_pct >= settings.paper_profit_take_pct:
                action = "close"
                reason = "profit_take"
            elif gross_pnl_pct <= -settings.paper_stop_loss_pct:
                action = "close"
                reason = "stop_loss"
            elif hold_cycles >= settings.paper_max_hold_cycles:
                action = "close"
                reason = "max_hold_cycles"

            decisions.append(
                {
                    "ticker": position.market_ticker,
                    "action": action,
                    "reason": reason,
                    "entry_price": round(position.entry_price, 4),
                    "exit_price": round(exit_price, 4),
                    "gross_pnl_pct": round(gross_pnl_pct * 100.0, 2),
                    "hold_cycles": hold_cycles,
                    "contracts": position.contracts,
                    "current_value": round(position.contracts * exit_price, 2),
                }
            )
        return decisions

    def buy_yes(self, candidate: ResearchCandidate, market: MarketSnapshot, cycle: int) -> PaperTrade | None:
        entry_decision = self.inspect_entry_decision(candidate, market, cycle)
        if not entry_decision.get("allowed"):
            return None
        price = float(entry_decision["price"])
        contracts = int(entry_decision["contracts"])
        notional = float(entry_decision["notional"])
        fee = float(entry_decision["fee"])
        total_cost = float(entry_decision["total_cost"])

        now = utc_now_iso()
        position = PaperPosition(
            market_ticker=candidate.market_ticker,
            title=candidate.title,
            contracts=contracts,
            entry_price=price,
            entry_cost=total_cost,
            current_price=_mark_price(market, fallback=price),
            current_value=notional,
            unrealized_pnl=round(notional - total_cost, 2),
            opened_at=now,
            updated_at=now,
            entry_cycle=cycle,
            thesis=candidate.thesis,
        )
        self.state = self.state.model_copy(
            update={
                "cash": round(self.state.cash - total_cost, 2),
                "positions": [*self.state.positions, position],
                "last_cycle": cycle,
                "updated_at": now,
            }
        )
        trade = PaperTrade(
            recorded_at=now,
            cycle=cycle,
            action="buy_yes",
            market_ticker=candidate.market_ticker,
            title=candidate.title,
            contracts=contracts,
            price=price,
            notional=notional,
            fee=fee,
            reason="strategy_entry",
        )
        self._save()
        self._record_trade(trade)
        return trade

    def evaluate_exits(self, market_map: dict[str, MarketSnapshot], cycle: int) -> list[PaperTrade]:
        executed: list[PaperTrade] = []
        remaining: list[PaperPosition] = []
        cooldowns = dict(self.state.cooldowns)
        for position in self.state.positions:
            market = market_map.get(position.market_ticker)
            if market is None:
                remaining.append(position)
                continue

            exit_price = _exit_price(market, fallback=position.current_price or position.entry_price)
            gross_pnl_pct = (exit_price - position.entry_price) / max(position.entry_price, 0.01)
            hold_cycles = max(0, cycle - position.entry_cycle)

            reason = ""
            if gross_pnl_pct >= settings.paper_profit_take_pct:
                reason = "profit_take"
            elif gross_pnl_pct <= -settings.paper_stop_loss_pct:
                reason = "stop_loss"
            elif hold_cycles >= settings.paper_max_hold_cycles:
                reason = "max_hold_cycles"

            if not reason:
                remaining.append(
                    position.model_copy(
                        update={
                            "current_price": exit_price,
                            "current_value": round(position.contracts * exit_price, 2),
                            "unrealized_pnl": round((position.contracts * exit_price) - position.entry_cost, 2),
                            "updated_at": utc_now_iso(),
                        }
                    )
                )
                continue

            sale_value = round(position.contracts * exit_price, 2)
            fee = _fee(sale_value, contracts=position.contracts)
            net_proceeds = round(sale_value - fee, 2)
            realized_pnl = round(net_proceeds - position.entry_cost, 2)
            executed.append(
                PaperTrade(
                    recorded_at=utc_now_iso(),
                    cycle=cycle,
                    action="sell_yes",
                    market_ticker=position.market_ticker,
                    title=position.title,
                    contracts=position.contracts,
                    price=exit_price,
                    notional=net_proceeds,
                    fee=fee,
                    realized_pnl=realized_pnl,
                    reason=reason,
                )
            )
            if reason == "stop_loss":
                cooldowns[position.market_ticker] = cycle + max(0, settings.paper_stop_loss_cooldown_cycles)

        if executed or len(remaining) != len(self.state.positions):
            self.state = self.state.model_copy(
                update={
                    "cash": round(self.state.cash + sum(trade.notional for trade in executed), 2),
                    "realized_pnl": round(
                        self.state.realized_pnl + sum(trade.realized_pnl for trade in executed), 2
                    ),
                    "positions": remaining,
                    "cooldowns": _prune_cooldowns(cooldowns, cycle),
                    "last_cycle": cycle,
                    "updated_at": utc_now_iso(),
                }
            )
            self._save()
            for trade in executed:
                self._record_trade(trade)
        elif cooldowns != self.state.cooldowns:
            self.state = self.state.model_copy(
                update={"cooldowns": _prune_cooldowns(cooldowns, cycle), "last_cycle": cycle, "updated_at": utc_now_iso()}
            )
            self._save()

        return executed

    def equity(self) -> float:
        return round(self.state.cash + sum(position.current_value for position in self.state.positions), 2)

    def _record_trade(self, trade: PaperTrade) -> None:
        append_jsonl(self.trades_path, trade.model_dump())

    def _save(self) -> None:
        atomic_write_json(self.state_path, self.state.model_dump())


def _contracts_for_cash(cash: float, price: float) -> int:
    if price <= 0:
        return 0
    return int(cash // price)


def _entry_price(market: MarketSnapshot) -> float:
    if market.yes_ask > 0:
        return round(min(1.0, market.yes_ask + settings.paper_entry_slippage), 3)
    if market.implied_yes_ask > 0:
        return round(min(1.0, market.implied_yes_ask + settings.paper_entry_slippage), 3)
    if market.last_price > 0:
        return round(min(1.0, market.last_price + settings.paper_entry_slippage), 3)
    return 0.0


def _exit_price(market: MarketSnapshot, fallback: float) -> float:
    if market.yes_bid > 0:
        return round(max(0.0, market.yes_bid - settings.paper_exit_slippage), 3)
    if market.last_price > 0:
        return round(max(0.0, market.last_price - settings.paper_exit_slippage), 3)
    return round(fallback, 3)


def _mark_price(market: MarketSnapshot, fallback: float) -> float:
    if settings.paper_realistic_execution and market.yes_bid > 0:
        return round(max(0.0, market.yes_bid - settings.paper_exit_slippage), 3)
    if market.last_price > 0:
        return round(market.last_price, 3)
    if market.yes_bid > 0 and market.yes_ask > 0:
        return round((market.yes_bid + market.yes_ask) / 2.0, 3)
    return round(fallback, 3)


def _fee(notional: float, *, contracts: int) -> float:
    bps_fee = notional * (settings.paper_fee_bps / 10000.0)
    per_contract_fee = max(0, contracts) * max(0.0, settings.paper_fee_per_contract_cents) / 100.0
    return round(max(bps_fee, per_contract_fee), 2)


def _entry_size(candidate: ResearchCandidate, market: MarketSnapshot) -> float:
    values = [
        candidate.entry_ask_size,
        candidate.implied_yes_ask_size,
        market.implied_yes_ask_size,
    ]
    for value in values:
        if value > 0:
            return float(value)
    return 0.0


def _profitability_check(candidate: ResearchCandidate, *, entry_price: float, exit_price: float) -> dict:
    if not settings.paper_realistic_execution:
        return {"ok": True, "disabled": True, "blockers": []}
    if entry_price <= 0:
        return {"ok": False, "blockers": ["paper:no_entry_price"]}

    target_price = candidate.target_exit_price or round(entry_price * (1.0 + settings.paper_profit_take_pct), 4)
    stop_price = candidate.stop_loss_price or round(max(0.01, entry_price * (1.0 - settings.paper_stop_loss_pct)), 4)
    expected_value_cents = candidate.expected_value_per_contract * 100.0
    if expected_value_cents <= 0:
        expected_value_cents = candidate.edge_bps / 100.0
    spread_cents = max(0.0, (entry_price - exit_price) * 100.0) if exit_price > 0 else 99.0
    target_profit_cents = max(0.0, (target_price - entry_price) * 100.0)
    stop_risk_cents = max(0.01, (entry_price - stop_price) * 100.0)
    estimated_cost_cents = spread_cents + max(0.0, settings.paper_estimated_round_trip_fee_cents)
    net_edge_cents = expected_value_cents - estimated_cost_cents
    reward_risk = target_profit_cents / stop_risk_cents if stop_risk_cents > 0 else 0.0
    cost_fraction_of_target = estimated_cost_cents / target_profit_cents if target_profit_cents > 0 else 999.0

    blockers: list[str] = []
    if spread_cents > settings.paper_max_spread * 100.0:
        blockers.append("paper:spread")
    if net_edge_cents < settings.paper_min_net_edge_cents:
        blockers.append("paper:net_edge")
    if reward_risk < settings.paper_min_reward_risk:
        blockers.append("paper:reward_risk")
    if cost_fraction_of_target > settings.paper_max_cost_fraction_of_target:
        blockers.append("paper:cost_vs_target")
    return {
        "ok": not blockers,
        "blockers": blockers,
        "entry_price": round(entry_price, 4),
        "exit_price": round(exit_price, 4),
        "target_price": round(target_price, 4),
        "stop_price": round(stop_price, 4),
        "expected_value_cents": round(expected_value_cents, 3),
        "spread_cents": round(spread_cents, 3),
        "estimated_cost_cents": round(estimated_cost_cents, 3),
        "net_edge_cents": round(net_edge_cents, 3),
        "reward_risk": round(reward_risk, 3),
        "cost_fraction_of_target": round(cost_fraction_of_target, 3),
    }


def _prune_cooldowns(cooldowns: dict[str, int], cycle: int) -> dict[str, int]:
    return {
        ticker: int(until_cycle)
        for ticker, until_cycle in cooldowns.items()
        if int(until_cycle or 0) >= cycle
    }
