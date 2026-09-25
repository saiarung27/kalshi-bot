from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from kalshi_bot.config import settings
from kalshi_bot.models import LiveRiskState
from kalshi_bot.utils.persistence import atomic_write_json, load_json_file


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


def parse_datetime(value: Any) -> datetime | None:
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
        local_order_ledger_payload: dict[str, Any] | None = None,
        local_position_ledger_payload: dict[str, Any] | None = None,
        auto_halt_on_reconcile_mismatch: bool = False,
    ) -> dict[str, Any]:
        balance_payload = balance_payload or {}
        positions_payload = positions_payload or {}
        orders_payload = orders_payload or {}

        balance_summary = self._balance_summary(balance_payload)
        exposure_summary = self._exposure_summary(positions_payload, ticker=ticker)
        orders_summary = self._orders_summary(orders_payload)
        order_rate_summary = self._order_rate_summary(orders_payload)
        daily_loss_summary = self._daily_loss_summary(positions_payload)
        reconcile_summary = self._reconcile_summary(
            orders_payload=orders_payload,
            positions_payload=positions_payload,
            local_order_ledger_payload=local_order_ledger_payload,
            local_position_ledger_payload=local_position_ledger_payload,
        )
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
            "open_positions": {
                "ok": exposure_summary["open_positions"] <= settings.live_max_open_positions,
                "open_positions": exposure_summary["open_positions"],
                "cap": settings.live_max_open_positions,
            },
            "planned_order_notional": {
                "ok": planned_cost_dollars <= settings.live_order_max_cost_cents / 100.0,
                "planned_max_cost_dollars": planned_cost_dollars,
                "single_order_cap_dollars": round(settings.live_order_max_cost_cents / 100.0, 2),
                "cap_dollars": settings.live_max_ticker_exposure_dollars,
            },
            "order_rate": {
                "ok": order_rate_summary["orders_last_hour"] <= settings.live_max_orders_per_hour,
                "orders_last_hour": order_rate_summary["orders_last_hour"],
                "window_minutes": order_rate_summary["window_minutes"],
                "cap": settings.live_max_orders_per_hour,
                "most_recent_order_at": order_rate_summary["most_recent_order_at"],
            },
            "open_orders": {
                "ok": orders_summary["open_like_orders"] <= settings.live_max_open_orders,
                "open_like_orders": orders_summary["open_like_orders"],
                "cap": settings.live_max_open_orders,
            },
            "reconcile": {
                "ok": reconcile_summary["ok"],
                **reconcile_summary,
            },
        }
        if auto_halt_on_reconcile_mismatch and not reconcile_summary["ok"]:
            self._record_reconcile_mismatch(reconcile_summary)
            self.enable_kill_switch(
                reason=(
                    f"reconcile_mismatch:{reconcile_summary['mismatch_count']}:"
                    f"{','.join(reconcile_summary['mismatch_reasons'][:3])}"
                )
            )
            checks["kill_switch"] = {
                "ok": False,
                "enabled": self.state.kill_switch_enabled,
                "reason": self.state.kill_switch_reason,
                "updated_at": self.state.kill_switch_updated_at,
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
                "orders_last_hour": order_rate_summary["orders_last_hour"],
                "open_like_orders": orders_summary["open_like_orders"],
                "daily_loss_dollars": daily_loss_summary["loss_dollars"],
                "reconcile_mismatch_count": reconcile_summary["mismatch_count"],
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

    def _order_rate_summary(self, payload: dict[str, Any]) -> dict[str, Any]:
        cutoff = utc_now() - timedelta(hours=1)
        orders_last_hour = 0
        most_recent_order_at = ""
        for row in payload.get("orders") or []:
            created_at = self._order_created_at(row)
            if created_at is None:
                continue
            if not most_recent_order_at or created_at.isoformat() > most_recent_order_at:
                most_recent_order_at = created_at.isoformat()
            if created_at >= cutoff:
                orders_last_hour += 1
        return {
            "orders_last_hour": orders_last_hour,
            "window_minutes": 60,
            "most_recent_order_at": most_recent_order_at,
        }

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

    def _reconcile_summary(
        self,
        *,
        orders_payload: dict[str, Any],
        positions_payload: dict[str, Any],
        local_order_ledger_payload: dict[str, Any] | None,
        local_position_ledger_payload: dict[str, Any] | None,
    ) -> dict[str, Any]:
        local_order_ledger_payload = local_order_ledger_payload or load_json_file(
            str(settings.order_ledger_file),
            default={},
        )
        local_position_ledger_payload = local_position_ledger_payload or load_json_file(
            str(settings.position_ledger_file),
            default={},
        )

        open_like_statuses = {"resting", "open", "pending"}
        venue_orders = orders_payload.get("orders") or []
        venue_orders_by_id = {
            str(row.get("order_id") or row.get("id") or ""): row
            for row in venue_orders
            if str(row.get("order_id") or row.get("id") or "")
        }
        venue_orders_by_client_id = {
            str(row.get("client_order_id") or ""): row
            for row in venue_orders
            if str(row.get("client_order_id") or "")
        }

        mismatches: list[dict[str, Any]] = []
        tracked_orders = local_order_ledger_payload.get("orders") or []
        for row in tracked_orders:
            order_id = str(row.get("order_id") or "")
            client_order_id = str(row.get("client_order_id") or "")
            local_status = str(row.get("status") or "").lower()
            venue_row = venue_orders_by_id.get(order_id) or venue_orders_by_client_id.get(client_order_id)
            venue_status = str((venue_row or {}).get("status") or "").lower()
            if local_status in open_like_statuses and venue_row is None:
                mismatches.append(
                    {
                        "kind": "tracked_open_order_missing_on_venue",
                        "order_id": order_id,
                        "client_order_id": client_order_id,
                        "ticker": str(row.get("ticker") or ""),
                        "local_status": local_status,
                    }
                )
            elif venue_row is not None and local_status and venue_status and local_status != venue_status:
                mismatches.append(
                    {
                        "kind": "tracked_order_status_mismatch",
                        "order_id": order_id,
                        "client_order_id": client_order_id,
                        "ticker": str(row.get("ticker") or ""),
                        "local_status": local_status,
                        "venue_status": venue_status,
                    }
                )

        venue_position_tickers = {
            str(row.get("ticker") or "")
            for row in (positions_payload.get("market_positions") or [])
            if self._position_is_open(row)
        }
        local_position_tickers = {
            str(row.get("ticker") or "")
            for row in (local_position_ledger_payload.get("positions") or [])
            if self._position_is_open(row)
        }
        for ticker in sorted(local_position_tickers - venue_position_tickers):
            mismatches.append({"kind": "local_position_missing_on_venue", "ticker": ticker})
        for ticker in sorted(venue_position_tickers - local_position_tickers):
            mismatches.append({"kind": "venue_position_missing_locally", "ticker": ticker})

        mismatch_reasons = list(dict.fromkeys(str(item.get("kind") or "") for item in mismatches if item.get("kind")))
        return {
            "ok": not mismatches,
            "mismatch_count": len(mismatches),
            "mismatch_reasons": mismatch_reasons,
            "details": mismatches[:25],
            "tracked_order_count": len(tracked_orders),
            "local_open_position_count": len(local_position_tickers),
            "venue_open_position_count": len(venue_position_tickers),
        }

    def _record_reconcile_mismatch(self, reconcile_summary: dict[str, Any]) -> None:
        self.state.last_reconcile_mismatch_at = utc_now_iso()
        self.state.last_reconcile_mismatch_reason = ",".join(reconcile_summary.get("mismatch_reasons") or [])
        self.state.updated_at = self.state.last_reconcile_mismatch_at
        self._save()

    def _order_created_at(self, row: dict[str, Any]) -> datetime | None:
        for key in ("created_at", "created_time", "createdAt", "created_ts", "created"):
            parsed = parse_datetime(row.get(key))
            if parsed is not None:
                return parsed
        return None

    def _position_is_open(self, row: dict[str, Any]) -> bool:
        return (
            abs(_safe_float(row.get("market_exposure_dollars") or row.get("position_cost_dollars") or 0.0)) > 0.0001
            or abs(_safe_float(row.get("position_fp") or 0.0)) > 0.0001
        )
