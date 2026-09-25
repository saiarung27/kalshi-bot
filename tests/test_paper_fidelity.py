"""Paper simulator fidelity: side-aware execution and modeled fee gate.

Bug 1 (wrong side): a NO-thesis candidate must open a NO-side position and
all entry/mark/exit/PnL math must run in NO-dollar terms. Previously paper.py
never read candidate.trade_side and hardcoded every position to long YES,
executing NO theses as the opposite of the thesis.

Bug 2 (fee-gate mismatch): the entry gate assumed a flat ~4c round trip via
the PAPER_ESTIMATED_ROUND_TRIP_FEE_CENTS setting while execution modeled
fees as max(25bps, 2c/contract) per leg. The gate now derives the round-trip
fee from the same per-contract fee model used at execution.
"""
import pytest

from kalshi_bot.config import settings
from kalshi_bot.models import MarketSnapshot, ResearchCandidate
from kalshi_bot.paper import (
    PaperPortfolio,
    _entry_price,
    _exit_price,
    _fee,
    _fee_per_contract,
    _modeled_round_trip_fee_cents,
    _profitability_check,
)


@pytest.fixture()
def portfolio(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "paper_state_path", str(tmp_path / "paper_state.json"))
    monkeypatch.setattr(settings, "paper_trades_path", str(tmp_path / "paper_trades.jsonl"))
    monkeypatch.setattr(settings, "paper_starting_cash", 1000.0)
    monkeypatch.setattr(settings, "paper_allocation_per_trade", 100.0)
    monkeypatch.setattr(settings, "paper_max_open_positions", 3)
    monkeypatch.setattr(settings, "paper_entry_slippage", 0.0)
    monkeypatch.setattr(settings, "paper_exit_slippage", 0.0)
    monkeypatch.setattr(settings, "paper_kelly_sizing_enabled", False)
    monkeypatch.setattr(settings, "paper_realistic_execution", False)
    monkeypatch.setattr(settings, "paper_min_top_book_contracts", 1.0)
    monkeypatch.setattr(settings, "paper_fee_bps", 25.0)
    monkeypatch.setattr(settings, "paper_fee_per_contract_cents", 2.0)
    monkeypatch.setattr(settings, "paper_profit_take_pct", 0.12)
    monkeypatch.setattr(settings, "paper_stop_loss_pct", 0.08)
    monkeypatch.setattr(settings, "paper_max_hold_cycles", 6)
    return PaperPortfolio()


def _market(**kw):
    base = dict(
        market_ticker="TST-26",
        title="Test market",
        yes_bid=0.60,
        yes_ask=0.65,
        last_price=0.62,
        volume=500.0,
        best_yes_bid_size=50.0,
        implied_yes_ask_size=50.0,
    )
    base.update(kw)
    return MarketSnapshot(**base)


def _candidate(side="yes", **kw):
    no = side == "no"
    base = dict(
        market_ticker="TST-26",
        title="Test market",
        trade_side=side,
        thesis="test thesis",
        last_price=0.62,
        yes_bid=0.60,
        yes_ask=0.65,
        volume=500.0,
        spread=0.05,
        side_probability=0.70,
        edge_bps=500.0,
        expected_value_per_contract=0.05,
        entry_price=0.40 if no else 0.65,
        exit_price=0.35 if no else 0.60,
        target_exit_price=0.50 if no else 0.75,
        stop_loss_price=0.35 if no else 0.60,
        entry_ask_size=50.0,
    )
    base.update(kw)
    return ResearchCandidate(**base)


# ---------------------------------------------------------------- bug 1: side

def test_no_thesis_routes_entry_through_no_book(portfolio):
    market = _market()  # NO ask = 1 - 0.60 = 0.40 ; NO bid = 1 - 0.65 = 0.35
    decision = portfolio.inspect_entry_decision(_candidate("no"), market, cycle=1)
    assert decision["allowed"] is True
    assert decision["side"] == "no"
    assert decision["price"] == pytest.approx(0.40)


def test_no_thesis_opens_no_position_with_correct_pnl_sign(portfolio):
    market = _market()
    trade = portfolio.enter_position(_candidate("no"), market, cycle=1)
    assert trade is not None
    assert trade.action == "buy_no"

    pos = portfolio.snapshot().positions[0]
    assert pos.side == "no"
    assert pos.entry_price == pytest.approx(0.40)
    assert pos.contracts == 250  # 100 // 0.40
    # entry fee: 250 contracts x 2c floor = $5.00 ; total cost $105.00
    assert pos.entry_cost == pytest.approx(105.00)
    assert portfolio.snapshot().cash == pytest.approx(895.00)

    # NO book mid marks the position in NO-dollar terms:
    # market moves to yes 0.45/0.50 -> NO ask 0.55, NO bid 0.50, mid 0.525
    market2 = _market(yes_bid=0.45, yes_ask=0.50, last_price=0.47)
    portfolio.sync_marks({"TST-26": market2}, cycle=2)
    marked = portfolio.snapshot().positions[0]
    assert marked.current_price == pytest.approx(0.525)
    assert marked.unrealized_pnl == pytest.approx(250 * 0.525 - 105.00)

    # NO rallied 0.40 -> 0.50 (+25%): profit-take fires, PnL must be positive.
    # (Old code opened long YES at 0.65 here; this same move was a YES loss.)
    closed = portfolio.evaluate_exits({"TST-26": market2}, cycle=2)
    assert len(closed) == 1
    assert closed[0].action == "sell_no"
    # sale 250 x 0.50 = 125.00, exit fee 250 x 2c = 5.00 -> net 120.00
    # realized = 120.00 - 105.00 = +15.00
    assert closed[0].realized_pnl == pytest.approx(15.00)
    assert portfolio.snapshot().realized_pnl == pytest.approx(15.00)
    assert portfolio.snapshot().positions == []


def test_no_exit_uses_no_bid_not_yes_bid(portfolio):
    assert _exit_price(_market(), "no", fallback=0.0) == pytest.approx(1.0 - 0.65)
    assert _exit_price(_market(), "yes", fallback=0.0) == pytest.approx(0.60)
    assert _entry_price(_market(), "no") == pytest.approx(1.0 - 0.60)
    assert _entry_price(_market(), "yes") == pytest.approx(0.65)


# ---------------------------------------------------------------- bug 2: fees

def test_fee_math_floor_and_bps_legs():
    # floor binds at default 25bps: 100 contracts @ $0.50 -> 100 x 2c = $2.00
    assert _fee(50.0, contracts=100) == pytest.approx(2.00)
    assert _fee_per_contract(0.50) == pytest.approx(0.02)
    # zero contracts -> zero fee (no phantom notional fee)
    assert _fee(50.0, contracts=0) == pytest.approx(0.00)


def test_fee_math_bps_binds_when_raised(monkeypatch):
    monkeypatch.setattr(settings, "paper_fee_bps", 1000.0)  # 10%
    # $0.90 x 10% = 9c/contract beats the 2c floor
    assert _fee_per_contract(0.90) == pytest.approx(0.09)
    assert _fee(90.0, contracts=100) == pytest.approx(9.00)
    # round trip: 9c entry + 9.5c exit = 18.5c
    assert _modeled_round_trip_fee_cents(0.90, 0.95) == pytest.approx(18.5)


def test_modeled_round_trip_fee_at_defaults():
    # 2c + 2c = 4c per contract at default settings
    assert _modeled_round_trip_fee_cents(0.40, 0.50) == pytest.approx(4.0)


def test_gate_rejects_candidate_whose_edge_is_eaten_by_fees(monkeypatch):
    monkeypatch.setattr(settings, "paper_fee_bps", 1000.0)  # 10%: bps binds
    monkeypatch.setattr(settings, "paper_realistic_execution", True)
    cand = _candidate(
        "yes",
        expected_value_per_contract=0.10,  # 10c gross edge
        edge_bps=1000.0,
        entry_price=0.90,
        exit_price=0.895,  # 0.5c spread
        target_exit_price=1.02,  # 12c target profit
        stop_loss_price=0.87,
    )
    res = _profitability_check(cand, entry_price=0.90, exit_price=0.895)
    # modeled round trip: 9c (entry) + 10.2c (exit) = 19.2c
    assert res["round_trip_fee_cents"] == pytest.approx(19.2)
    # net = 10 - 0.5 - 19.2 = -9.7c < 3c minimum -> rejected.
    # (Under the old flat-4c fiction this candidate PASSED the net-edge gate.)
    assert res["ok"] is False
    assert "paper:net_edge" in res["blockers"]


def test_gate_passes_candidate_that_clears_modeled_fees(monkeypatch):
    monkeypatch.setattr(settings, "paper_realistic_execution", True)
    cand = _candidate(
        "yes",
        expected_value_per_contract=0.10,
        edge_bps=1000.0,
        entry_price=0.50,
        exit_price=0.495,  # 0.5c spread
        target_exit_price=0.62,  # 12c target profit
        stop_loss_price=0.45,
    )
    res = _profitability_check(cand, entry_price=0.50, exit_price=0.495)
    assert res["round_trip_fee_cents"] == pytest.approx(4.0)
    # net = 10 - 0.5 - 4 = 5.5c >= 3c ; rr = 12/5 = 2.4 ; cost/target = 4.5/12
    assert res["ok"] is True, res["blockers"]


# ---------------------------------------------------------------- regression

def test_yes_thesis_behavior_unchanged(portfolio):
    market = _market()
    trade = portfolio.enter_position(_candidate("yes"), market, cycle=1)
    assert trade is not None
    assert trade.action == "buy_yes"
    pos = portfolio.snapshot().positions[0]
    assert pos.side == "yes"
    assert pos.entry_price == pytest.approx(0.65)
    assert pos.contracts == 153  # 100 // 0.65
    # notional 153 x 0.65 = 99.45 ; fee 153 x 2c = 3.06 ; total 102.51
    assert pos.entry_cost == pytest.approx(102.51)

    # YES rallies 0.65 -> 0.75 (+15.4%): profit-take
    market2 = _market(yes_bid=0.75, yes_ask=0.80, last_price=0.77)
    closed = portfolio.evaluate_exits({"TST-26": market2}, cycle=2)
    assert len(closed) == 1
    assert closed[0].action == "sell_yes"
    # sale 153 x 0.75 = 114.75 ; exit fee 3.06 -> net 111.69
    # realized = 111.69 - 102.51 = 9.18
    assert closed[0].realized_pnl == pytest.approx(9.18)
