from __future__ import annotations

from datetime import datetime
from typing import Any


def safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def parse_iso(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def elapsed_seconds(started_at: str, ended_at: str) -> float:
    start = parse_iso(started_at)
    end = parse_iso(ended_at)
    if start is None or end is None:
        return 0.0
    return max(0.0, (end - start).total_seconds())


def cents_to_dollars(value: float) -> float:
    if value <= 0:
        return 0.0
    if value > 1.0:
        return value / 100.0
    return value


def extract_fill_price_dollars(payload: dict[str, Any], fallback_price_cents: int = 0) -> float:
    for key in (
        "price_dollars",
        "yes_price_dollars",
        "no_price_dollars",
        "price",
        "yes_price",
        "no_price",
    ):
        price = safe_float(payload.get(key))
        if price > 0:
            return cents_to_dollars(price)
    return cents_to_dollars(float(fallback_price_cents))


def slippage_bps(*, intended_price_dollars: float, fill_price_dollars: float, action: str) -> float:
    if intended_price_dollars <= 0 or fill_price_dollars <= 0:
        return 0.0
    raw = ((fill_price_dollars - intended_price_dollars) / intended_price_dollars) * 10000.0
    if str(action or "").lower() == "sell":
        raw *= -1.0
    return raw


def fill_quality_score(*, slippage_bps_value: float, fill_count: float) -> float:
    count_bonus = min(0.25, max(0.0, fill_count / 100.0))
    slippage_penalty = min(1.0, abs(slippage_bps_value) / 500.0)
    return max(0.0, min(1.0, 0.75 - (0.50 * slippage_penalty) + count_bonus))


def realized_return_ratio(*, realized_pnl_dollars: float, exposure_dollars: float) -> float:
    if exposure_dollars <= 0:
        return 0.0
    return realized_pnl_dollars / exposure_dollars
