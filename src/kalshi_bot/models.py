from __future__ import annotations

import hashlib
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Kalshi V2 order translation (yes/no vocabulary -> V2 single YES book)
#
# Kalshi retired the legacy order endpoint: POST /portfolio/orders returns
# HTTP 410 (deprecated_v1_order_endpoint) since June 2026. Order writes go
# through the V2 event-market family (POST /portfolio/events/orders) which is
# a single YES book: side is "bid" (buy YES) or "ask" (sell YES), price is a
# fixed-point YES-dollar string, count is a fixed-point string, and
# time_in_force + self_trade_prevention_type are required.
#
# The bot keeps its yes/no/buy/sell vocabulary at the call-site level;
# translation happens here, inside the payload builders.
# ---------------------------------------------------------------------------

_V2_BOOK_SIDE: dict[tuple[str, str], str] = {
    ("yes", "buy"): "bid",
    ("yes", "sell"): "ask",
    ("no", "buy"): "ask",  # buying NO == selling YES at the complement
    ("no", "sell"): "bid",  # selling NO == buying YES at the complement
}

_V2_SELF_TRADE_PREVENTION = "taker_at_cross"


def v2_book_side(side: str, action: str) -> str:
    """Map (yes/no, buy/sell) onto the V2 single-book side (bid/ask)."""
    try:
        return _V2_BOOK_SIDE[(side.lower(), action.lower())]
    except KeyError:
        raise ValueError(f"invalid side/action: {side!r}/{action!r}") from None


def v2_yes_price_dollars(side: str, action: str, price_cents: int) -> str:
    """Price in cents on the traded side -> V2 fixed-point YES dollar string."""
    if not 1 <= price_cents <= 99:
        raise ValueError(f"price_cents must be 1..99, got {price_cents}")
    key = (side.lower(), action.lower())
    if key in (("yes", "buy"), ("yes", "sell")):
        yes_cents = price_cents
    elif key in (("no", "buy"), ("no", "sell")):
        yes_cents = 100 - price_cents
    else:
        raise ValueError(f"invalid side/action: {side!r}/{action!r}")
    return f"{(Decimal(yes_cents) / 100):.4f}"


def v2_count_str(count) -> str:
    """Count -> V2 fixed-point string (quantized to 0.01, must be positive)."""
    d = Decimal(str(count)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if d <= 0:
        raise ValueError(f"count must be positive, got {count}")
    return format(d, "f")


class MarketSnapshot(BaseModel):
    market_ticker: str
    title: str = ""
    subtitle: str = ""
    status: str = ""
    last_price: float = 0.0
    yes_bid: float = 0.0
    yes_ask: float = 0.0
    volume: float = 0.0
    open_interest: float = 0.0
    best_yes_bid_size: float = 0.0
    best_no_bid: float = 0.0
    best_no_bid_size: float = 0.0
    implied_yes_ask: float = 0.0
    implied_no_ask: float = 0.0
    implied_yes_ask_size: float = 0.0
    yes_depth_contracts: float = 0.0
    no_depth_contracts: float = 0.0
    book_tradeable: bool = False
    close_time: str = ""
    raw_market: dict = Field(default_factory=dict)


class ResearchCandidate(BaseModel):
    market_ticker: str
    title: str
    strategy: str = "research_screen"
    market_regime: str = "two_sided"
    trade_side: Literal["yes", "no"] = "yes"
    thesis: str
    last_price: float
    yes_bid: float
    yes_ask: float
    volume: float
    spread: float
    inferred_true_probability: float = 0.0
    side_probability: float = 0.0
    confidence: float = 0.0
    edge_bps: float = 0.0
    expected_value_per_contract: float = 0.0
    entry_price: float = 0.0
    exit_price: float = 0.0
    target_exit_price: float = 0.0
    stop_loss_price: float = 0.0
    executable: bool = False
    execution_quality_score: float = 0.0
    liquidity_score: float = 0.0
    exit_feasibility_score: float = 0.0
    bid_support_ratio: float = 0.0
    entry_ask_size: float = 0.0
    exit_bid_size: float = 0.0
    entry_depth_contracts: float = 0.0
    exit_depth_contracts: float = 0.0
    best_yes_bid_size: float = 0.0
    implied_yes_ask_size: float = 0.0
    yes_depth_contracts: float = 0.0
    no_depth_contracts: float = 0.0
    execution_notes: str = ""
    profit_taking_strategy: str = ""


class PaperPosition(BaseModel):
    market_ticker: str
    title: str
    side: Literal["yes"] = "yes"
    contracts: int
    entry_price: float
    entry_cost: float
    current_price: float
    current_value: float
    unrealized_pnl: float
    opened_at: str
    updated_at: str
    entry_cycle: int
    thesis: str = ""


class PaperState(BaseModel):
    cash: float
    realized_pnl: float = 0.0
    positions: list[PaperPosition] = Field(default_factory=list)
    cooldowns: dict[str, int] = Field(default_factory=dict)
    last_cycle: int = 0
    updated_at: str = ""


class PaperTrade(BaseModel):
    recorded_at: str
    cycle: int
    action: Literal["buy_yes", "sell_yes"]
    market_ticker: str
    title: str
    contracts: int
    price: float
    notional: float
    fee: float = 0.0
    realized_pnl: float = 0.0
    reason: str


class OrderPreviewRequest(BaseModel):
    ticker: str
    action: Literal["buy", "sell"] = "buy"
    side: Literal["yes", "no"] = "yes"
    count: int = 1
    yes_price: int = 50
    max_cost: int = 100
    time_in_force: str = "immediate_or_cancel"
    idempotency_key: str = ""
    signal_id: str = ""

    def to_order_payload(self) -> dict:
        """Build the POST /portfolio/events/orders JSON body (V2).

        `yes_price` is the limit price in cents on the traded side
        (1..99); it is translated to the V2 YES-dollar fixed-point price,
        and (side, action) to the V2 bid/ask side.
        """
        return {
            "ticker": self.ticker,
            "side": v2_book_side(self.side, self.action),
            "count": v2_count_str(self.count),
            "price": v2_yes_price_dollars(self.side, self.action, self.yes_price),
            "time_in_force": self.normalized_time_in_force(),
            "self_trade_prevention_type": _V2_SELF_TRADE_PREVENTION,
            "client_order_id": self.client_order_id(),
        }

    def to_amend_payload(
        self, *, price_cents: int | None = None, count: int | None = None
    ) -> dict:
        """Build the POST /portfolio/events/orders/{id}/amend JSON body (V2)."""
        payload = {
            "ticker": self.ticker,
            "side": v2_book_side(self.side, self.action),
            "price": v2_yes_price_dollars(
                self.side, self.action,
                self.yes_price if price_cents is None else price_cents,
            ),
        }
        if count is not None:
            payload["count"] = v2_count_str(count)
        return payload

    def normalized_time_in_force(self) -> str:
        value = str(self.time_in_force or "").strip().lower()
        aliases = {
            "ioc": "immediate_or_cancel",
            "immediate_or_cancel": "immediate_or_cancel",
            "fok": "fill_or_kill",
            "fill_or_kill": "fill_or_kill",
            "gtc": "good_till_canceled",
            "good_till_canceled": "good_till_canceled",
        }
        return aliases.get(value, "immediate_or_cancel")

    def client_order_id(self) -> str:
        basis = (
            f"{self.ticker}|{self.action}|{self.side}|{self.count}|"
            f"{self.yes_price}|{self.max_cost}|{self.time_in_force}|{self.idempotency_key}"
        )
        digest = hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]
        return f"krb-{digest}"


class TrackedOrder(BaseModel):
    order_id: str = ""
    client_order_id: str = ""
    signal_id: str = ""
    ticker: str = ""
    side: str = ""
    action: str = ""
    count: int = 0
    yes_price: int = 0
    status: str = ""
    last_response: dict = Field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""


class OrderLedger(BaseModel):
    orders: list[TrackedOrder] = Field(default_factory=list)
    updated_at: str = ""


class DemoPosition(BaseModel):
    ticker: str
    position_fp: str = "0.00"
    total_traded_dollars: str = "0.0000"
    market_exposure_dollars: str = "0.0000"
    realized_pnl_dollars: str = "0.0000"
    fees_paid_dollars: str = "0.0000"
    last_updated_ts: str = ""
    related_order_ids: list[str] = Field(default_factory=list)
    related_client_order_ids: list[str] = Field(default_factory=list)
    related_signal_ids: list[str] = Field(default_factory=list)
    related_signal_sides: dict[str, str] = Field(default_factory=dict)


class PositionLedger(BaseModel):
    positions: list[DemoPosition] = Field(default_factory=list)
    source: str = "portfolio_positions"
    updated_at: str = ""


class LiveRiskState(BaseModel):
    kill_switch_enabled: bool = False
    kill_switch_reason: str = ""
    kill_switch_updated_at: str = ""
    baseline_day: str = ""
    baseline_realized_pnl_dollars: float = 0.0
    last_reconcile_mismatch_at: str = ""
    last_reconcile_mismatch_reason: str = ""
    updated_at: str = ""


class LiveManagedTrade(BaseModel):
    ticker: str
    side: Literal["yes", "no"] = "yes"
    signal_id: str = ""
    status: str = "pending_entry"
    entry_order_id: str = ""
    entry_client_order_id: str = ""
    exit_order_id: str = ""
    exit_client_order_id: str = ""
    contracts: int = 0
    entry_price: float = 0.0
    target_price: float = 0.0
    stop_price: float = 0.0
    max_hold_minutes: int = 0
    opened_at: str = ""
    closed_at: str = ""
    updated_at: str = ""
    last_mark_price: float = 0.0
    last_marked_at: str = ""
    unrealized_return_pct: float = 0.0
    exit_price: float = 0.0
    exit_reason: str = ""
    realized_pnl_dollars: float = 0.0
    notes: str = ""


class LiveTradeState(BaseModel):
    trades: list[LiveManagedTrade] = Field(default_factory=list)
    cooldowns: dict[str, str] = Field(default_factory=dict)
    family_cooldowns: dict[str, str] = Field(default_factory=dict)
    consecutive_loss_count: int = 0
    last_closed_trade_key: str = ""
    updated_at: str = ""
