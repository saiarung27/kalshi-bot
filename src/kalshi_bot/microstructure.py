from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Any

from kalshi_bot.config import settings
from kalshi_bot.models import MarketSnapshot, ResearchCandidate


@dataclass(slots=True)
class _BookMemory:
    logit_mid: deque[float]


_MEMORY: dict[str, _BookMemory] = {}


def assess_candidate_microstructure(
    candidate: ResearchCandidate | dict[str, Any],
    market: MarketSnapshot | None = None,
    *,
    tradeability: dict[str, Any] | None = None,
    mode: str = "paper",
    update_memory: bool = True,
) -> dict[str, Any]:
    ticker = _get(candidate, "market_ticker") or _get(candidate, "ticker")
    side = str(_get(candidate, "trade_side") or _get(candidate, "side") or "yes").lower()
    entry_price = _safe_float((tradeability or {}).get("entry_price")) or _safe_float(_get(candidate, "entry_price"))
    exit_price = _safe_float((tradeability or {}).get("exit_price")) or _safe_float(_get(candidate, "exit_price"))
    entry_size = _safe_float((tradeability or {}).get("entry_size")) or _entry_size(candidate, market, side)
    exit_size = _safe_float((tradeability or {}).get("exit_size")) or _exit_size(candidate, market, side)
    entry_depth = _safe_float((tradeability or {}).get("entry_depth")) or _entry_depth(candidate, market, side)
    exit_depth = _safe_float((tradeability or {}).get("exit_depth")) or _exit_depth(candidate, market, side)
    bid_support_ratio = _safe_float((tradeability or {}).get("bid_support_ratio")) or _safe_float(
        _get(candidate, "bid_support_ratio")
    )

    mid = _bounded_probability((entry_price + exit_price) / 2.0) if entry_price > 0 and exit_price > 0 else 0.0
    if mid <= 0:
        reference = _safe_float(_get(candidate, "side_probability")) or _safe_float(_get(candidate, "last_price"))
        mid = _bounded_probability(reference)
    spread_cents = max(0.0, (entry_price - exit_price) * 100.0) if entry_price > 0 and exit_price > 0 else 99.0
    entropy = binary_entropy(mid)
    imbalance = book_imbalance(entry_size=entry_size, exit_size=exit_size)
    logit_mid = logit(mid)
    logit_move = _rolling_logit_move(ticker=ticker, side=side, logit_mid=logit_mid, update=update_memory)
    toxicity_score = _toxicity_score(
        spread_cents=spread_cents,
        imbalance=imbalance,
        logit_move=logit_move,
        entropy=entropy,
        entry_size=entry_size,
        exit_size=exit_size,
        entry_depth=entry_depth,
        exit_depth=exit_depth,
    )

    gate_enabled = settings.paper_microstructure_gate_enabled if mode == "paper" else settings.live_microstructure_gate_enabled
    min_entropy = settings.paper_min_entropy if mode == "paper" else settings.live_min_entropy
    max_imbalance = settings.paper_max_book_imbalance if mode == "paper" else settings.live_max_book_imbalance
    max_logit_move = settings.paper_max_logit_move if mode == "paper" else settings.live_max_logit_move
    min_top = settings.paper_min_top_book_contracts if mode == "paper" else settings.live_assist_min_top_book_contracts
    min_depth = settings.live_assist_min_depth_contracts

    blockers: list[str] = []
    if gate_enabled:
        if entropy < min_entropy:
            blockers.append(f"{mode}:low_entropy")
        if imbalance > max_imbalance and min(entry_size, exit_size) < min_top:
            blockers.append(f"{mode}:book_imbalance")
        if logit_move > max_logit_move:
            blockers.append(f"{mode}:logit_jump")
        if entry_size < min_top:
            blockers.append(f"{mode}:thin_entry")
        if exit_size < min_top:
            blockers.append(f"{mode}:thin_exit")
        if entry_depth > 0 and entry_depth < min_depth:
            blockers.append(f"{mode}:thin_entry_depth")
        if exit_depth > 0 and exit_depth < min_depth:
            blockers.append(f"{mode}:thin_exit_depth")
        if bid_support_ratio > 0 and bid_support_ratio < settings.observe_execution_min_bid_ratio:
            blockers.append(f"{mode}:weak_bid_support")

    return {
        "ok": not blockers,
        "disabled": not gate_enabled,
        "blockers": blockers,
        "ticker": ticker,
        "side": side,
        "entry_price": round(entry_price, 4),
        "exit_price": round(exit_price, 4),
        "spread_cents": round(spread_cents, 3),
        "mid_probability": round(mid, 4),
        "entropy": round(entropy, 4),
        "book_imbalance": round(imbalance, 4),
        "logit_mid": round(logit_mid, 4),
        "logit_move": round(logit_move, 4),
        "toxicity_score": round(toxicity_score, 4),
        "entry_size": round(entry_size, 2),
        "exit_size": round(exit_size, 2),
        "entry_depth": round(entry_depth, 2),
        "exit_depth": round(exit_depth, 2),
        "bid_support_ratio": round(bid_support_ratio, 4),
        "thresholds": {
            "min_entropy": min_entropy,
            "max_book_imbalance": max_imbalance,
            "max_logit_move": max_logit_move,
            "min_top_book_contracts": min_top,
            "min_depth_contracts": min_depth,
        },
    }


def kelly_sizing(
    candidate: ResearchCandidate | dict[str, Any],
    *,
    entry_price: float,
    bankroll: float,
    max_cash: float,
) -> dict[str, Any]:
    price = _bounded_probability(entry_price)
    probability = _bounded_probability(_safe_float(_get(candidate, "side_probability")) or _safe_float(_get(candidate, "inferred_true_probability")))
    confidence = max(0.0, min(1.0, _safe_float(_get(candidate, "confidence"))))
    if price <= 0 or price >= 1 or probability <= 0:
        return {"enabled": False, "reason": "invalid_inputs", "cash": max_cash, "contracts": 0}
    b = (1.0 - price) / price
    q = 1.0 - probability
    raw_fraction = ((probability * b) - q) / b if b > 0 else 0.0
    uncertainty_haircut = 0.25 + (0.75 * confidence)
    fractional = max(0.0, raw_fraction) * max(0.0, settings.paper_kelly_fraction) * uncertainty_haircut
    capped_fraction = min(fractional, max(0.0, settings.paper_kelly_max_fraction))
    cash = min(max_cash, max(0.0, bankroll * capped_fraction))
    contracts = int(cash // price) if price > 0 else 0
    return {
        "enabled": settings.paper_kelly_sizing_enabled,
        "probability": round(probability, 4),
        "entry_price": round(price, 4),
        "net_odds": round(b, 4),
        "raw_fraction": round(raw_fraction, 6),
        "confidence": round(confidence, 4),
        "uncertainty_haircut": round(uncertainty_haircut, 4),
        "fractional_kelly": round(fractional, 6),
        "capped_fraction": round(capped_fraction, 6),
        "cash": round(cash, 2),
        "contracts": contracts,
    }


def binary_entropy(probability: float) -> float:
    p = _bounded_probability(probability)
    return float(-(p * math.log2(p)) - ((1.0 - p) * math.log2(1.0 - p)))


def logit(probability: float) -> float:
    p = _bounded_probability(probability)
    return math.log(p / (1.0 - p))


def book_imbalance(*, entry_size: float, exit_size: float) -> float:
    total = max(0.0, entry_size) + max(0.0, exit_size)
    if total <= 0:
        return 1.0
    return abs(entry_size - exit_size) / total


def _rolling_logit_move(*, ticker: str, side: str, logit_mid: float, update: bool) -> float:
    key = f"{ticker}:{side}"
    memory = _MEMORY.get(key)
    if memory is None:
        memory = _BookMemory(logit_mid=deque(maxlen=12))
        _MEMORY[key] = memory
    previous = list(memory.logit_mid)
    move = max((abs(logit_mid - value) for value in previous), default=0.0)
    if update:
        memory.logit_mid.append(logit_mid)
    return move


def _toxicity_score(
    *,
    spread_cents: float,
    imbalance: float,
    logit_move: float,
    entropy: float,
    entry_size: float,
    exit_size: float,
    entry_depth: float,
    exit_depth: float,
) -> float:
    spread_component = min(1.0, spread_cents / max(settings.paper_max_spread * 100.0, 1.0))
    jump_component = min(1.0, logit_move / max(settings.paper_max_logit_move, 0.01))
    entropy_component = max(0.0, 1.0 - entropy)
    top_thin = 1.0 - min(1.0, min(entry_size, exit_size) / max(settings.live_assist_min_top_book_contracts, 1.0))
    depth_thin = 0.0
    if entry_depth > 0 and exit_depth > 0:
        depth_thin = 1.0 - min(1.0, min(entry_depth, exit_depth) / max(settings.live_assist_min_depth_contracts, 1.0))
    return min(
        1.0,
        (0.25 * spread_component)
        + (0.25 * imbalance)
        + (0.20 * jump_component)
        + (0.15 * top_thin)
        + (0.10 * entropy_component)
        + (0.05 * depth_thin),
    )


def _entry_size(candidate: ResearchCandidate | dict[str, Any], market: MarketSnapshot | None, side: str) -> float:
    if side == "yes":
        return _first_positive(_get(candidate, "entry_ask_size"), _get(candidate, "implied_yes_ask_size"), getattr(market, "implied_yes_ask_size", 0.0))
    return _first_positive(_get(candidate, "entry_ask_size"), getattr(market, "best_yes_bid_size", 0.0))


def _exit_size(candidate: ResearchCandidate | dict[str, Any], market: MarketSnapshot | None, side: str) -> float:
    if side == "yes":
        return _first_positive(_get(candidate, "exit_bid_size"), _get(candidate, "best_yes_bid_size"), getattr(market, "best_yes_bid_size", 0.0))
    return _first_positive(_get(candidate, "exit_bid_size"), getattr(market, "best_no_bid_size", 0.0))


def _entry_depth(candidate: ResearchCandidate | dict[str, Any], market: MarketSnapshot | None, side: str) -> float:
    if side == "yes":
        return _first_positive(_get(candidate, "entry_depth_contracts"), getattr(market, "no_depth_contracts", 0.0))
    return _first_positive(_get(candidate, "entry_depth_contracts"), getattr(market, "yes_depth_contracts", 0.0))


def _exit_depth(candidate: ResearchCandidate | dict[str, Any], market: MarketSnapshot | None, side: str) -> float:
    if side == "yes":
        return _first_positive(_get(candidate, "exit_depth_contracts"), getattr(market, "yes_depth_contracts", 0.0))
    return _first_positive(_get(candidate, "exit_depth_contracts"), getattr(market, "no_depth_contracts", 0.0))


def _get(candidate: ResearchCandidate | dict[str, Any], key: str) -> Any:
    if isinstance(candidate, dict):
        return candidate.get(key)
    return getattr(candidate, key, None)


def _first_positive(*values: Any) -> float:
    for value in values:
        parsed = _safe_float(value)
        if parsed > 0:
            return parsed
    return 0.0


def _bounded_probability(value: float) -> float:
    return min(0.999, max(0.001, _safe_float(value)))


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError, AttributeError):
        return 0.0
