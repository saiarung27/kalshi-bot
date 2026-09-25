from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from kalshi_bot.config import settings
from kalshi_bot.models import LiveManagedTrade, LiveTradeState
from kalshi_bot.order_ledger import LocalOrderLedger
from kalshi_bot.position_ledger import LocalPositionLedger
from kalshi_bot.utils.persistence import atomic_write_json, load_json_file


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


def parse_iso(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def family_key_for_ticker(ticker: str) -> str:
    parts = str(ticker or "").strip().split("-")
    if len(parts) >= 2:
        return "-".join(parts[:2])
    return str(ticker or "").strip()


class LiveTradeManager:
    def __init__(self) -> None:
        self.path = str(settings.live_trade_state_file)
        self.state = self._load()

    def _load(self) -> LiveTradeState:
        payload = load_json_file(self.path, default=None)
        if payload:
            return LiveTradeState.model_validate(payload)
        state = LiveTradeState(updated_at=utc_now_iso())
        self._save(state)
        return state

    def _save(self, state: LiveTradeState | None = None) -> None:
        if state is not None:
            self.state = state
        self.state.updated_at = utc_now_iso()
        atomic_write_json(self.path, self.state.model_dump())

    def active_trades(self) -> list[LiveManagedTrade]:
        return [
            trade
            for trade in self.state.trades
            if trade.status in {"pending_entry", "open", "pending_exit"}
        ]

    def active_trade_for_ticker(self, ticker: str) -> LiveManagedTrade | None:
        for trade in reversed(self.state.trades):
            if trade.ticker == ticker and trade.status in {"pending_entry", "open", "pending_exit"}:
                return trade
        return None

    def is_in_cooldown(self, ticker: str) -> bool:
        until = parse_iso(self.state.cooldowns.get(ticker))
        return until is not None and until > utc_now()

    def active_cooldowns(self) -> dict[str, str]:
        now = utc_now()
        return {
            ticker: until
            for ticker, until in self.state.cooldowns.items()
            if (parse_iso(until) or now) > now
        }

    def active_family_cooldowns(self) -> dict[str, str]:
        now = utc_now()
        return {
            family: until
            for family, until in self.state.family_cooldowns.items()
            if (parse_iso(until) or now) > now
        }

    def is_family_in_cooldown(self, ticker: str) -> bool:
        until = parse_iso(self.state.family_cooldowns.get(family_key_for_ticker(ticker)))
        return until is not None and until > utc_now()

    def prune_cooldowns(self) -> None:
        now = utc_now()
        cooldowns = {
            ticker: until
            for ticker, until in self.state.cooldowns.items()
            if (parse_iso(until) or now) > now
        }
        family_cooldowns = {
            family: until
            for family, until in self.state.family_cooldowns.items()
            if (parse_iso(until) or now) > now
        }
        if cooldowns != self.state.cooldowns or family_cooldowns != self.state.family_cooldowns:
            self.state = self.state.model_copy(
                update={"cooldowns": cooldowns, "family_cooldowns": family_cooldowns}
            )
            self._save()

    def record_entry_submission(
        self,
        *,
        ticker: str,
        side: str,
        signal_id: str,
        contracts: int,
        entry_price: float,
        entry_order_id: str,
        entry_client_order_id: str,
        target_price: float,
        stop_price: float,
        max_hold_minutes: int,
        notes: str = "",
    ) -> LiveManagedTrade:
        existing = self.active_trade_for_ticker(ticker)
        if existing is not None:
            updated = existing.model_copy(
                update={
                    "signal_id": signal_id or existing.signal_id,
                    "status": "pending_entry",
                    "contracts": contracts or existing.contracts,
                    "entry_price": entry_price or existing.entry_price,
                    "entry_order_id": entry_order_id or existing.entry_order_id,
                    "entry_client_order_id": entry_client_order_id or existing.entry_client_order_id,
                    "target_price": target_price or existing.target_price,
                    "stop_price": stop_price or existing.stop_price,
                    "max_hold_minutes": max_hold_minutes or existing.max_hold_minutes,
                    "updated_at": utc_now_iso(),
                    "notes": notes or existing.notes,
                }
            )
            self._upsert(updated)
            return updated

        trade = LiveManagedTrade(
            ticker=ticker,
            side=str(side or "yes").lower(),
            signal_id=signal_id,
            status="pending_entry",
            entry_order_id=entry_order_id,
            entry_client_order_id=entry_client_order_id,
            contracts=max(0, int(contracts or 0)),
            entry_price=round(float(entry_price or 0.0), 4),
            target_price=round(float(target_price or 0.0), 4),
            stop_price=round(float(stop_price or 0.0), 4),
            max_hold_minutes=max(0, int(max_hold_minutes or 0)),
            opened_at=utc_now_iso(),
            updated_at=utc_now_iso(),
            notes=notes,
        )
        self._upsert(trade)
        return trade

    def record_exit_submission(
        self,
        *,
        ticker: str,
        exit_order_id: str,
        exit_client_order_id: str,
        exit_reason: str,
        notes: str = "",
    ) -> LiveManagedTrade | None:
        trade = self.active_trade_for_ticker(ticker)
        if trade is None:
            return None
        updated = trade.model_copy(
            update={
                "status": "pending_exit",
                "exit_order_id": exit_order_id or trade.exit_order_id,
                "exit_client_order_id": exit_client_order_id or trade.exit_client_order_id,
                "exit_reason": exit_reason or trade.exit_reason,
                "updated_at": utc_now_iso(),
                "notes": notes or trade.notes,
            }
        )
        self._upsert(updated)
        return updated

    def sync_with_ledgers(
        self,
        *,
        order_ledger: LocalOrderLedger,
        position_ledger: LocalPositionLedger,
    ) -> None:
        self.prune_cooldowns()
        position_by_ticker = {position.ticker: position for position in position_ledger.list_positions()}
        updated_trades: list[LiveManagedTrade] = []
        changed = False

        for trade in self.state.trades:
            position = position_by_ticker.get(trade.ticker)
            contracts = max(0, int(round(abs(_safe_float(getattr(position, "position_fp", 0.0))))))
            market_exposure = _safe_float(getattr(position, "market_exposure_dollars", 0.0))
            realized_pnl = _safe_float(getattr(position, "realized_pnl_dollars", 0.0))
            entry_order = order_ledger.find(
                order_id=trade.entry_order_id,
                client_order_id=trade.entry_client_order_id,
            )
            exit_order = order_ledger.find(
                order_id=trade.exit_order_id,
                client_order_id=trade.exit_client_order_id,
            )

            next_status = trade.status
            next_closed_at = trade.closed_at
            next_contracts = trade.contracts

            if contracts > 0 or market_exposure > 0:
                next_contracts = max(trade.contracts, contracts)
                if trade.status in {"pending_entry", "open"}:
                    next_status = "open"
                elif trade.status == "pending_exit":
                    next_status = "pending_exit"
            else:
                entry_status = str(getattr(entry_order, "status", "") or "").lower()
                exit_status = str(getattr(exit_order, "status", "") or "").lower()
                if trade.status == "pending_entry" and entry_status in {"canceled", "cancelled", "rejected", "expired"}:
                    next_status = "closed"
                    next_closed_at = trade.closed_at or utc_now_iso()
                elif trade.status == "pending_exit":
                    if exit_status in {"canceled", "cancelled", "rejected", "expired"}:
                        next_status = "open"
                    else:
                        next_status = "closed"
                        next_closed_at = trade.closed_at or utc_now_iso()
                elif trade.status == "open" and exit_order is not None:
                    next_status = "closed"
                    next_closed_at = trade.closed_at or utc_now_iso()
                elif trade.status == "open" and entry_status in {"filled", "executed", "partially_filled", "partial_fill"}:
                    next_status = "closed"
                    next_closed_at = trade.closed_at or utc_now_iso()

            updated = trade.model_copy(
                update={
                    "status": next_status,
                    "contracts": next_contracts,
                    "closed_at": next_closed_at,
                    "realized_pnl_dollars": round(realized_pnl, 4),
                    "updated_at": utc_now_iso(),
                }
            )
            if next_status == "closed" and trade.exit_reason == "stop_loss":
                cooldown_until = utc_now() + timedelta(minutes=max(1, settings.live_stop_loss_cooldown_minutes))
                self.state.cooldowns[trade.ticker] = cooldown_until.isoformat()
            if next_status == "closed" and trade.status != "closed":
                closed_key = (
                    f"{trade.ticker}|{trade.entry_order_id}|{trade.exit_order_id}|"
                    f"{next_closed_at or ''}"
                )
                if closed_key != self.state.last_closed_trade_key:
                    is_loss = realized_pnl < 0 or trade.exit_reason == "stop_loss"
                    if is_loss:
                        cooldown_until = utc_now() + timedelta(
                            minutes=max(1, settings.live_loss_family_cooldown_minutes)
                        )
                        self.state.family_cooldowns[family_key_for_ticker(trade.ticker)] = (
                            cooldown_until.isoformat()
                        )
                        self.state.consecutive_loss_count = max(0, self.state.consecutive_loss_count) + 1
                    elif realized_pnl > 0:
                        self.state.consecutive_loss_count = 0
                    self.state.last_closed_trade_key = closed_key
            if updated != trade:
                changed = True
            updated_trades.append(updated)

        if changed or updated_trades != self.state.trades:
            self.state = self.state.model_copy(update={"trades": updated_trades})
            self._save()

    def mark_trade(
        self,
        *,
        ticker: str,
        last_mark_price: float,
        unrealized_return_pct: float,
        notes: str = "",
    ) -> LiveManagedTrade | None:
        trade = self.active_trade_for_ticker(ticker)
        if trade is None:
            return None
        updated = trade.model_copy(
            update={
                "last_mark_price": round(float(last_mark_price or 0.0), 4),
                "last_marked_at": utc_now_iso(),
                "unrealized_return_pct": round(float(unrealized_return_pct or 0.0), 4),
                "updated_at": utc_now_iso(),
                "notes": notes or trade.notes,
            }
        )
        self._upsert(updated)
        return updated

    def summary(self) -> dict[str, Any]:
        self.prune_cooldowns()
        active = self.active_trades()
        open_trades = [trade for trade in active if trade.status == "open"]
        pending_entry = [trade for trade in active if trade.status == "pending_entry"]
        pending_exit = [trade for trade in active if trade.status == "pending_exit"]
        return {
            "active_trades": len(active),
            "open_trades": len(open_trades),
            "pending_entry_trades": len(pending_entry),
            "pending_exit_trades": len(pending_exit),
            "cooldowns": self.active_cooldowns(),
            "family_cooldowns": self.active_family_cooldowns(),
            "consecutive_loss_count": self.state.consecutive_loss_count,
            "tickers": [trade.ticker for trade in active],
            "rows": [
                {
                    "ticker": trade.ticker,
                    "side": trade.side,
                    "status": trade.status,
                    "contracts": trade.contracts,
                    "entry_price": trade.entry_price,
                    "target_price": trade.target_price,
                    "stop_price": trade.stop_price,
                    "last_mark_price": trade.last_mark_price,
                    "unrealized_return_pct": trade.unrealized_return_pct,
                    "exit_reason": trade.exit_reason,
                    "opened_at": trade.opened_at,
                    "updated_at": trade.updated_at,
                }
                for trade in active
            ],
        }

    def _upsert(self, tracked: LiveManagedTrade) -> None:
        replaced = False
        trades: list[LiveManagedTrade] = []
        for trade in self.state.trades:
            if tracked.signal_id and trade.signal_id == tracked.signal_id:
                trades.append(tracked)
                replaced = True
            elif trade.ticker == tracked.ticker and trade.status in {"pending_entry", "open", "pending_exit"}:
                trades.append(tracked)
                replaced = True
            else:
                trades.append(trade)
        if not replaced:
            trades.append(tracked)
        self.state = self.state.model_copy(update={"trades": trades})
        self._save()
