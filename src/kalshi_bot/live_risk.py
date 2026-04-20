from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from kalshi_bot.config import settings
from kalshi_bot.models import LiveRiskState
from kalshi_bot.utils.persistence import atomic_write_json, load_json_file


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


class LiveRiskManager:
    def __init__(self) -> None:
        self.path = str(settings.live_risk_state_file)
        self.state = self._load()

    def _load(self) -> LiveRiskState:
        payload = load_json_file(self.path, default=None)
        if payload:
            return LiveRiskState.model_validate(payload)
        state = LiveRiskState(updated_at=utc_now_iso())
        self._save(state)
        return state

    def _save(self, state: LiveRiskState | None = None) -> None:
        if state is not None:
            self.state = state
        atomic_write_json(self.path, self.state.model_dump())

    def enable_kill_switch(self, *, reason: str) -> LiveRiskState:
        self.state.kill_switch_enabled = True
        self.state.kill_switch_reason = reason.strip() or "manual_kill_switch"
        self.state.kill_switch_updated_at = utc_now_iso()
        self.state.updated_at = self.state.kill_switch_updated_at
        self._save()
        return self.state

    def disable_kill_switch(self, *, reason: str) -> LiveRiskState:
        self.state.kill_switch_enabled = False
        self.state.kill_switch_reason = reason.strip() or "manual_kill_switch_cleared"
        self.state.kill_switch_updated_at = utc_now_iso()
        self.state.updated_at = self.state.kill_switch_updated_at
        self._save()
        return self.state

    def snapshot(self) -> dict[str, Any]:
        return self.state.model_dump()

    def assess(
        self,
        *,
        ticker: str = "",
        planned_max_cost_cents: int = 0,
        balance_payload: dict[str, Any] | None = None,
        positions_payload: dict[str, Any] | None = None,
        orders_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        balance_payload = balance_payload or {}
        positions_payload = positions_payload or {}
        orders_payload = orders_payload or {}

        balance_summary = self._balance_summary(balance_payload)
        exposure_summary = self._exposure_summary(positions_payload, ticker=ticker)
        orders_summary = self._orders_summary(orders_payload)
        daily_loss_summary = self._daily_loss_summary(positions_payload)
        planned_cost_dollars = round(planned_max_cost_cents / 100.0, 2)
        projected_total_exposure = round(exposure_summary["total_exposure_dollars"] + planned_cost_dollars, 4)
        projected_ticker_exposure = round(exposure_summary["ticker_exposure_dollars"] + planned_cost_dollars, 4)

        checks = {
            "kill_switch": {
                "ok": not self.state.kill_switch_enabled,
                "enabled": self.state.kill_switch_enabled,
                "reason": self.state.kill_switch_reason,
                "updated_at": self.state.kill_switch_updated_at,
            },
            "min_balance": {
                "ok": balance_summary["balance_dollars"] >= settings.live_min_balance_dollars,
                "balance_dollars": balance_summary["balance_dollars"],
                "required_balance_dollars": settings.live_min_balance_dollars,
            },
            "daily_loss_cap": {
                "ok": daily_loss_summary["loss_dollars"] <= settings.live_daily_loss_cap_dollars,
                "loss_dollars": daily_loss_summary["loss_dollars"],
                "cap_dollars": settings.live_daily_loss_cap_dollars,
                "baseline_day": daily_loss_summary["baseline_day"],
                "baseline_realized_pnl_dollars": daily_loss_summary["baseline_realized_pnl_dollars"],
                "current_realized_pnl_dollars": daily_loss_summary["current_realized_pnl_dollars"],
            },
            "total_exposure": {
                "ok": projected_total_exposure <= settings.live_max_total_exposure_dollars,
                "current_exposure_dollars": exposure_summary["total_exposure_dollars"],
                "projected_exposure_dollars": projected_total_exposure,
                "cap_dollars": settings.live_max_total_exposure_dollars,
            },
            "ticker_exposure": {
                "ok": projected_ticker_exposure <= settings.live_max_ticker_exposure_dollars,
                "ticker": ticker,
                "current_exposure_dollars": exposure_summary["ticker_exposure_dollars"],
                "projected_exposure_dollars": projected_ticker_exposure,
                "cap_dollars": settings.live_max_ticker_exposure_dollars,
            },
            "planned_order_notional": {
                "ok": planned_cost_dollars <= settings.live_order_max_cost_cents / 100.0,
                "planned_max_cost_dollars": planned_cost_dollars,
                "single_order_cap_dollars": round(settings.live_order_max_cost_cents / 100.0, 2),
                "cap_dollars": settings.live_max_ticker_exposure_dollars,
            },
            "open_orders": {
                "ok": orders_summary["open_like_orders"] <= settings.live_max_open_orders,
                "open_like_orders": orders_summary["open_like_orders"],
                "cap": settings.live_max_open_orders,
            },
        }
        ok = all(bool(item.get("ok")) for item in checks.values())
        return {
            "ok": ok,
            "checks": checks,
            "summary": {
                "balance_dollars": balance_summary["balance_dollars"],
                "total_exposure_dollars": exposure_summary["total_exposure_dollars"],
                "ticker_exposure_dollars": exposure_summary["ticker_exposure_dollars"],
                "open_positions": exposure_summary["open_positions"],
                "open_like_orders": orders_summary["open_like_orders"],
                "daily_loss_dollars": daily_loss_summary["loss_dollars"],
            },
            "state": self.snapshot(),
        }

    def _balance_summary(self, payload: dict[str, Any]) -> dict[str, float]:
        balance = _safe_float(
            payload.get("balance")
            or payload.get("available_balance")
            or payload.get("balance_dollars")
            or 0.0
        )
        return {"balance_dollars": balance}

    def _exposure_summary(self, payload: dict[str, Any], *, ticker: str) -> dict[str, float | int]:
        market_positions = payload.get("market_positions") or []
        total_exposure = 0.0
        ticker_exposure = 0.0
        open_positions = 0
        for row in market_positions:
            exposure = _safe_float(row.get("market_exposure_dollars") or row.get("position_cost_dollars") or 0.0)
            if exposure <= 0:
                continue
            open_positions += 1
            total_exposure += exposure
            if ticker and str(row.get("ticker") or "") == ticker:
                ticker_exposure += exposure
        return {
            "total_exposure_dollars": round(total_exposure, 4),
            "ticker_exposure_dollars": round(ticker_exposure, 4),
            "open_positions": open_positions,
        }

    def _orders_summary(self, payload: dict[str, Any]) -> dict[str, int]:
        open_like = 0
        for row in payload.get("orders") or []:
            status = str(row.get("status") or "").lower()
            if status in {"resting", "open", "pending"}:
                open_like += 1
        return {"open_like_orders": open_like}

    def _daily_loss_summary(self, payload: dict[str, Any]) -> dict[str, Any]:
        current_realized = round(
            sum(
                _safe_float(row.get("realized_pnl_dollars") or 0.0)
                for row in (payload.get("market_positions") or [])
            ),
            4,
        )
        today = utc_now().date().isoformat()
        if self.state.baseline_day != today:
            self.state.baseline_day = today
            self.state.baseline_realized_pnl_dollars = current_realized
            self.state.updated_at = utc_now_iso()
            self._save()
        loss = max(0.0, self.state.baseline_realized_pnl_dollars - current_realized)
        return {
            "baseline_day": self.state.baseline_day,
            "baseline_realized_pnl_dollars": self.state.baseline_realized_pnl_dollars,
            "current_realized_pnl_dollars": current_realized,
            "loss_dollars": round(loss, 4),
        }
