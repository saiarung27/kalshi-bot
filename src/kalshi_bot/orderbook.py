from __future__ import annotations

from typing import Any

from kalshi_bot.config import settings


def summarize_orderbook(orderbook: dict[str, Any]) -> dict[str, Any]:
    book = orderbook.get("orderbook_fp") or orderbook
    yes_levels = _normalize_levels(book.get("yes_dollars") or [])
    no_levels = _normalize_levels(book.get("no_dollars") or [])

    best_yes_bid = yes_levels[0]["price"] if yes_levels else 0.0
    best_no_bid = no_levels[0]["price"] if no_levels else 0.0
    best_yes_bid_size = yes_levels[0]["quantity"] if yes_levels else 0.0
    best_no_bid_size = no_levels[0]["quantity"] if no_levels else 0.0
    implied_yes_ask = 0.0
    implied_no_ask = 0.0
    if best_no_bid > 0:
        implied_yes_ask = max(0.01, min(0.99, 1.0 - best_no_bid))
    if best_yes_bid > 0:
        implied_no_ask = max(0.01, min(0.99, 1.0 - best_yes_bid))
    implied_yes_ask_size = best_no_bid_size if implied_yes_ask > 0 else 0.0
    implied_no_ask_size = best_yes_bid_size if implied_no_ask > 0 else 0.0

    spread = 0.0
    if best_yes_bid > 0 and implied_yes_ask > 0:
        spread = max(0.0, implied_yes_ask - best_yes_bid)

    bid_support_ratio = 0.0
    if best_yes_bid > 0 and implied_yes_ask > 0:
        bid_support_ratio = min(1.0, best_yes_bid / implied_yes_ask)

    depth_window = max(0.0, settings.live_assist_depth_window_cents / 100.0)
    yes_depth_contracts = _depth_within_window(yes_levels, floor_price=max(0.0, best_yes_bid - depth_window))
    no_depth_contracts = _depth_within_window(no_levels, floor_price=max(0.0, best_no_bid - depth_window))

    tradeable = bool(
        yes_levels
        and no_levels
        and best_yes_bid > 0
        and implied_yes_ask > 0
        and best_yes_bid_size >= settings.live_assist_min_top_book_contracts
        and implied_yes_ask_size >= settings.live_assist_min_top_book_contracts
        and yes_depth_contracts >= settings.live_assist_min_depth_contracts
        and no_depth_contracts >= settings.live_assist_min_depth_contracts
        and implied_yes_ask <= settings.live_assist_max_implied_yes_ask
        and spread <= settings.live_assist_max_spread
        and bid_support_ratio >= settings.observe_execution_min_bid_ratio
    )
    return {
        "best_yes_bid": round(best_yes_bid, 4) if best_yes_bid else None,
        "best_yes_bid_size": round(best_yes_bid_size, 2) if best_yes_bid_size else 0.0,
        "best_no_bid": round(best_no_bid, 4) if best_no_bid else None,
        "best_no_bid_size": round(best_no_bid_size, 2) if best_no_bid_size else 0.0,
        "implied_yes_ask": round(implied_yes_ask, 4) if implied_yes_ask else None,
        "implied_yes_ask_size": round(implied_yes_ask_size, 2) if implied_yes_ask_size else 0.0,
        "implied_no_ask": round(implied_no_ask, 4) if implied_no_ask else None,
        "implied_no_ask_size": round(implied_no_ask_size, 2) if implied_no_ask_size else 0.0,
        "spread": round(spread, 4),
        "bid_support_ratio": round(bid_support_ratio, 4),
        "yes_depth_contracts": round(yes_depth_contracts, 2),
        "no_depth_contracts": round(no_depth_contracts, 2),
        "depth_window_cents": settings.live_assist_depth_window_cents,
        "yes_levels_count": len(yes_levels),
        "no_levels_count": len(no_levels),
        "tradeable": tradeable,
    }


def _normalize_levels(levels: list[Any]) -> list[dict[str, float]]:
    normalized: list[dict[str, float]] = []
    for level in levels:
        price = 0.0
        quantity = 0.0
        if isinstance(level, dict):
            price = _safe_float(level.get("price"))
            quantity = _safe_float(level.get("quantity") or level.get("size"))
        elif isinstance(level, (list, tuple)) and len(level) >= 2:
            price = _safe_float(level[0])
            quantity = _safe_float(level[1])
        if price <= 0 or quantity <= 0:
            continue
        normalized.append({"price": price, "quantity": quantity})
    normalized.sort(key=lambda row: row["price"], reverse=True)
    return normalized


def _depth_within_window(levels: list[dict[str, float]], *, floor_price: float) -> float:
    total = 0.0
    for level in levels:
        if level["price"] < floor_price:
            continue
        total += level["quantity"]
    return total


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError, AttributeError):
        return 0.0
